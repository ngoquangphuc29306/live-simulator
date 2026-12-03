"""Agent-side storage. World model, facts, pending questions and dedup live in LangGraph state, not here."""
import asyncio
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Integer, String, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Grant(Base):
    __tablename__ = "grants"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String)
    token_enc: Mapped[str] = mapped_column(String)
    scopes: Mapped[list] = mapped_column(JSON)
    limits: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    session_version: Mapped[int] = mapped_column(Integer, server_default="0")


class Task(Base):
    """Summary for the Console list only; the task's truth (and its SSE cursor) is the LangGraph checkpoint."""
    __tablename__ = "tasks"
    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    grant_id: Mapped[str] = mapped_column(String, index=True)
    task: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DemoPayment(Base):
    __tablename__ = "demo_payments"
    operation_id: Mapped[str] = mapped_column(String, primary_key=True)
    receipt: Mapped[dict] = mapped_column(JSON)


async def account_task(session: AsyncSession, task_id: str, account_id: str) -> Task | None:
    task = await session.get(Task, task_id)
    owner = await session.get(Grant, task.grant_id) if task else None
    return task if owner and owner.account_id == account_id else None


class Trace(Base):
    __tablename__ = "trace"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String, index=True)
    node: Mapped[str] = mapped_column(String)
    reason_code: Mapped[str] = mapped_column(String)
    evidence: Mapped[list] = mapped_column(JSON)
    data: Mapped[dict] = mapped_column(JSON)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class BuyerPreference(Base):
    """Per-account KOL/KOC favorites and personalized shopping profile stored in agent-db."""
    __tablename__ = "buyer_preferences"
    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    favorite_creators: Mapped[list] = mapped_column(JSON, default=list)
    preferred_categories: Mapped[list] = mapped_column(JSON, default=list)
    default_max_total_vnd: Mapped[int | None] = mapped_column(Integer, nullable=True)
    default_close_mode: Mapped[str] = mapped_column(String, default="confirm_first")
    profile_data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class LearnedOrder(Base):
    __tablename__ = "buyer_learned_orders"
    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    order_id: Mapped[str] = mapped_column(String, primary_key=True)


class ChatSession(Base):
    """Conversational chatbot session tying buyer context, multi-turn draft, and active hunting task."""
    __tablename__ = "chat_sessions"
    session_id: Mapped[str] = mapped_column(String, primary_key=True)
    account_id: Mapped[str] = mapped_column(String, index=True)
    grant_id: Mapped[str] = mapped_column(String, index=True)
    active_task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    draft: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChatMessage(Base):
    """Rich chatbot message carrying natural text, structured recommendation/status cards, and action chips."""
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String, index=True)
    role: Mapped[str] = mapped_column(String)  # "user" | "assistant" | "event"
    text: Mapped[str] = mapped_column(String)
    cards: Mapped[list] = mapped_column(JSON, default=list)
    actions: Mapped[list] = mapped_column(JSON, default=list)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Database:
    def __init__(self, url: str, **engine_options):
        self.start_lock = asyncio.Lock()
        self.engine = create_async_engine(url, pool_pre_ping=True, **engine_options)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # Non-destructive online schema upgrade for existing Postgres deployments
            if conn.dialect.name == "postgresql":
                await conn.execute(text("ALTER TABLE grants ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 0"))
                await conn.execute(
                    text("ALTER TABLE buyer_preferences ADD COLUMN IF NOT EXISTS profile_data JSON")
                )
                await conn.execute(text("""
                    INSERT INTO buyer_learned_orders (account_id, order_id)
                    SELECT account_id, purchase->>'orderId'
                    FROM buyer_preferences
                    CROSS JOIN LATERAL json_array_elements(profile_data->'recent_purchases') AS purchase
                    WHERE purchase->>'orderId' IS NOT NULL
                    ON CONFLICT DO NOTHING
                """))

    async def close(self) -> None:
        await self.engine.dispose()


class TraceLogger:
    def __init__(self, db: Database):
        self.db = db

    async def log(self, task_id: str, node: str, reason_code: str, evidence: list[str],
                  data: dict, latency_ms: int | None) -> None:
        async with self.db.session.begin() as s:
            s.add(Trace(task_id=task_id, node=node, reason_code=reason_code,
                        evidence=evidence, data=data, latency_ms=latency_ms))

    async def list_after(self, task_id: str, after_id: int) -> list[tuple[int, dict]]:
        """Rows newer than `after_id`, oldest first, so a stream does not reread the whole history."""
        async with self.db.session() as s:
            rows = await s.scalars(select(Trace).where(Trace.task_id == task_id, Trace.id > after_id).order_by(Trace.id))
            return [(r.id, {"node": r.node, "reason_code": r.reason_code, "evidence": r.evidence,
                            "data": r.data, "latency_ms": r.latency_ms}) for r in rows]

    async def list(self, task_id: str) -> list[dict]:
        async with self.db.session() as s:
            rows = await s.scalars(select(Trace).where(Trace.task_id == task_id).order_by(Trace.id))
            return [{"node": r.node, "reason_code": r.reason_code, "evidence": r.evidence,
                     "data": r.data, "latency_ms": r.latency_ms} for r in rows]
