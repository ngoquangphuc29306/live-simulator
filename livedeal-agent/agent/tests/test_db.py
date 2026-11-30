"""Needs the Agent's PostgreSQL: `docker compose up -d` in livedeal-agent/."""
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


def test_schema_only_keeps_summary_tables():
    assert set(Base.metadata.tables.keys()) == {"grants", "tasks", "trace"}
    assert not hasattr(Database, "mark_processed")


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
