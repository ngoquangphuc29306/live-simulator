"""Agent-side storage. World model, facts and pending questions live in LangGraph state, not here."""
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Integer, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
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


class Task(Base):
    """Summary for the Console list only; the task's truth (and its SSE cursor) is the LangGraph checkpoint."""
    __tablename__ = "tasks"
    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    grant_id: Mapped[str] = mapped_column(String, index=True)
    task: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Action(Base):
    __tablename__ = "actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String, index=True)
    tool: Mapped[str] = mapped_column(String)
    args: Mapped[dict] = mapped_column(JSON)
    idempotency_key: Mapped[str] = mapped_column(String, unique=True)
    status: Mapped[str] = mapped_column(String)
    reason_code: Mapped[str | None] = mapped_column(String, nullable=True)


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


class ProcessedEvent(Base):
    __tablename__ = "processed_events"
    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String, primary_key=True)


class Database:
    def __init__(self, url: str, **engine_options):
        self.engine = create_async_engine(url, pool_pre_ping=True, **engine_options)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self.engine.dispose()

    async def mark_processed(self, task_id: str, event_id: str) -> bool:
        """True the first time this task sees this event."""
        try:
            async with self.session.begin() as s:
                s.add(ProcessedEvent(task_id=task_id, event_id=event_id))
        except IntegrityError:
            return False
        return True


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
