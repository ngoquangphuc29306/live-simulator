from livedeal.db import Database, TraceLogger


async def make_db(tmp_path):
    db = Database(f"sqlite+aiosqlite:///{tmp_path / 'a.db'}")
    await db.init()
    return db


async def test_event_is_processed_only_once_per_task(tmp_path):
    db = await make_db(tmp_path)
    assert await db.mark_processed("t1", "e1") is True
    assert await db.mark_processed("t1", "e1") is False
    assert await db.mark_processed("t2", "e1") is True
    await db.close()


async def test_trace_is_stored_in_order(tmp_path):
    db = await make_db(tmp_path)
    trace = TraceLogger(db)
    await trace.log("t1", "perceive", "OK", ["e1"], {"a": 1}, 5)
    await trace.log("t1", "decide", "WAIT", [], {}, None)
    rows = await trace.list("t1")
    assert [r["node"] for r in rows] == ["perceive", "decide"]
    assert rows[0]["evidence"] == ["e1"] and rows[0]["data"] == {"a": 1}
    await db.close()
