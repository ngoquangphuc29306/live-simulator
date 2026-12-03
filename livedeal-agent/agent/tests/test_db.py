"""Needs the Agent's PostgreSQL: `docker compose up -d` in livedeal-agent/."""
import asyncio
import uuid

import pytest
from sqlalchemy import text

from livedeal.config import Settings
from livedeal.db import Base, Database, TraceLogger


@pytest.fixture
async def db():
    """A throwaway schema per test, dropped afterwards, so real data is never touched."""
    url = Settings().database_url
    schema = f"test_{uuid.uuid4().hex}"
    admin = Database(url)
    async with admin.engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    database = Database(url, connect_args={"server_settings": {"search_path": schema}})
    await database.init()
    yield database
    await database.close()
    async with admin.engine.begin() as conn:
        await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    await admin.close()


def test_the_default_database_is_postgres(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AGENT_DB_PASSWORD", raising=False)
    s = Settings(_env_file=None)
    assert s.database_url == "postgresql+asyncpg://livedeal:change-me@127.0.0.1:5433/livedeal"
    assert Settings(_env_file=None, agent_db_password="secret").database_url.endswith(":secret@127.0.0.1:5433/livedeal")
    assert Settings(_env_file=None, agent_db_password="secret", database_url="postgresql+asyncpg://u:p@db:5432/x").database_url == "postgresql+asyncpg://u:p@db:5432/x"


def test_schema_keeps_task_summaries_and_buyer_chat_tables():
    assert set(Base.metadata.tables.keys()) == {
        "grants", "tasks", "demo_payments", "trace", "buyer_preferences", "chat_sessions", "chat_messages", "buyer_learned_orders",
    }
    assert not hasattr(Database, "mark_processed")


@pytest.mark.postgres
async def test_profile_records_distinct_orders_once_under_concurrency(db):
    from livedeal.chat_orchestrator import ChatOrchestrator

    orch = ChatOrchestrator(db, runtime=None)
    await asyncio.gather(*(orch.learn_from_order("buyer", order_id=str(i), total_vnd=100)
                           for i in [1, 2, 1, 3, 2, 3]))
    profile = await orch.get_preferences("buyer")
    assert profile.learned_stats["totalOrders"] == 3
    assert {p["orderId"] for p in profile.recent_purchases} == {"1", "2", "3"}


@pytest.mark.postgres
async def test_profile_upgrade_remembers_existing_order_after_eviction(db):
    from livedeal.chat_orchestrator import ChatOrchestrator
    from livedeal.db import BuyerPreference

    async with db.session.begin() as s:
        s.add(BuyerPreference(account_id="old", profile_data={
            "recent_purchases": [{"orderId": "legacy"}], "learned_stats": {"totalOrders": 1},
        }))
    await db.init()
    orch = ChatOrchestrator(db, runtime=None)
    for i in range(10):
        await orch.learn_from_order("old", order_id=str(i))
    profile = await orch.learn_from_order("old", order_id="legacy")
    assert profile.learned_stats["totalOrders"] == 11


@pytest.mark.postgres
async def test_trace_is_stored_in_order(db):
    trace = TraceLogger(db)
    await trace.log("t1", "perceive", "OK", ["e1"], {"a": 1}, 5)
    await trace.log("t1", "decide", "WAIT", [], {}, None)
    rows = await trace.list("t1")
    assert [r["node"] for r in rows] == ["perceive", "decide"]
    assert rows[0]["evidence"] == ["e1"] and rows[0]["data"] == {"a": 1}


@pytest.mark.postgres
async def test_trace_after_an_id_returns_only_newer_rows(db):
    log = TraceLogger(db)
    await log.log("t1", "a", "ONE", [], {}, None)
    first = (await log.list_after("t1", 0))[-1][0]
    await log.log("t1", "b", "TWO", [], {}, None)
    await log.log("t2", "c", "OTHER", [], {}, None)
    assert [row["reason_code"] for _, row in await log.list_after("t1", first)] == ["TWO"]
