import asyncio

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.graph import make_serde
from livedeal.models import ShoppingTask, TaskState
from livedeal.runtime import Supervisor, TaskLimitError
from tests.fakes import FakePlatform


def make_task(task_id: str = "task_1", live_id: str = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b") -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": live_id,
        "shopId": "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": 1_500_000,
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
    })


async def test_skeleton_runs_snapshot_events_and_commits_cursor():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task()

    worker = await sup.start(task, account_id="acc-1", client=fp)
    await worker.wait_idle()

    state = await sup.get_state(task.task_id)
    assert state is not None
    assert state["sse_cursor"] == "e7f3a1:3"
    assert len(state["world"].cart) == 3

    af_id = "a1000000-0000-4000-8000-000000000002"
    fp.pin(af_id)
    fp.end_live()

    final = await sup.wait(task.task_id)
    assert final is not None
    assert final["status"] == TaskState.ENDED
    assert final["world"].pinned == af_id
    assert final["sse_cursor"] == fp.cursor
    assert sup.active_count() == 0


async def test_supervisor_enforces_one_task_per_account_and_user_stop():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))

    worker = await sup.start(make_task("t1"), account_id="acc-1", client=fp)
    await worker.wait_idle()
    with pytest.raises(TaskLimitError) as exc:
        await sup.start(make_task("t2"), account_id="acc-1", client=fp)
    assert exc.value.code == "TASK_RUNNING"

    await sup.submit_user_action("t1", {"type": "USER_STOPPED"})
    final = await sup.wait("t1")
    assert final is not None and final["status"] == TaskState.ENDED


async def test_cursor_expired_takes_new_snapshot():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_exp")

    orig_get_snapshot = fp.get_snapshot
    calls = 0

    async def get_snapshot_then_expire(live_id: str):
        nonlocal calls
        calls += 1
        snap = await orig_get_snapshot(live_id)
        if calls == 1:
            fp.expire_cursor("epoch2")
        return snap

    fp.get_snapshot = get_snapshot_then_expire

    worker = await sup.start(task, account_id="acc-exp", client=fp)
    await worker.wait_idle()
    # Wait briefly for SSE producer to hit CURSOR_EXPIRED and enqueue snapshot #2
    for _ in range(50):
        if calls >= 2:
            break
        await asyncio.sleep(0.01)
    await worker.wait_idle()
    fp.end_live()

    final = await sup.wait(task.task_id)
    assert final is not None
    assert calls == 2
    assert final["sse_cursor"].startswith("epoch2:")
    assert final["status"] == TaskState.ENDED
