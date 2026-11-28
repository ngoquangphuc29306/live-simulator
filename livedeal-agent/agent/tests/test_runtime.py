import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.graph import make_serde
from livedeal.models import ShoppingTask, TaskState
from livedeal.runtime import Supervisor, TaskLimitError
from tests.fakes import FakePlatform

LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"


def make_task(
    task_id: str = "task_1",
    live_id: str = LIVE_ID,
    *,
    deadline_at: datetime | None = None,
    confirm_timeout_s: int = 300,
) -> ShoppingTask:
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
        "limits": {"maxQuestions": 3, "questionCooldownS": 30, "replyTimeoutS": 60, "confirmTimeoutS": confirm_timeout_s},
        "deadlineAt": deadline_at.isoformat() if deadline_at else None,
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

    fp.pin(AF500_ID)
    fp.end_live()

    final = await sup.wait(task.task_id)
    assert final is not None
    assert final["status"] == TaskState.ENDED
    assert final["world"].pinned == AF500_ID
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


async def test_supervisor_enforces_ten_tasks_system_limit():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))

    for i in range(10):
        w = await sup.start(make_task(f"sys_{i}"), account_id=f"acc_{i}", client=fp)
        await w.wait_idle()

    with pytest.raises(TaskLimitError) as exc:
        await sup.start(make_task("sys_10"), account_id="acc_10", client=fp)
    assert exc.value.code == "SYSTEM_LIMIT_EXCEEDED"
    await sup.stop_all()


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


async def test_deadline_timer_stops_task():
    now = datetime.now(UTC)
    fp = FakePlatform(now=lambda: datetime.now(UTC))
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_deadline", deadline_at=now + timedelta(milliseconds=60))

    await sup.start(task, account_id="acc-dl", client=fp)
    final = await sup.wait(task.task_id, timeout=3.0)
    assert final is not None
    assert final["status"] == TaskState.ENDED
    assert final["stopped"] is True


async def test_user_action_and_event_processed_in_order():
    """Concurrent platform event + user action are serialized through the single TaskInbox without races."""
    fp = FakePlatform(now=lambda: datetime.now(UTC))
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000, "is_pinned": True}
    )
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_serial")

    worker = await sup.start(task, account_id="acc-ser", client=fp)
    await worker.wait_idle()
    st = await sup.get_state(task.task_id)
    assert st["card"] is not None
    card_id = st["card"].card_id

    # Enqueue a price update AND a user reject at the same instant -> both processed cleanly without crashing
    fp.update_item(AF500_ID, stock=4)
    await sup.submit_user_action(task.task_id, {"type": "USER_REJECTED", "card_id": card_id, "stop": True})

    final = await sup.wait(task.task_id)
    assert final is not None
    assert final["status"] == TaskState.ENDED
    assert final["order"] is None
    assert fp.my_cart == {}  # Agent removed the cart item it added


async def test_restart_resumes_from_checkpoint():
    """New worker sharing the same checkpointer resumes with preserved state, cursor, and restored confirm timer."""
    base_now = datetime.now(UTC)
    fp = FakePlatform(now=lambda: datetime.now(UTC))
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000, "is_pinned": True}
    )
    saver = MemorySaver(serde=make_serde())
    task = make_task("t_resume", confirm_timeout_s=1)

    # First run: takes snapshot (1 call), proposes card with ~1s expiry, then crashes/cancels
    sup1 = Supervisor(checkpointer=saver)
    w1 = await sup1.start(task, account_id="acc-res", client=fp)
    await w1.wait_idle()
    st1 = await sup1.get_state(task.task_id)
    assert st1["card"] is not None
    saved_cursor = st1["sse_cursor"]
    assert fp.snapshot_calls == 1

    # Simulate abrupt crash of worker 1 (cancel task directly without USER_STOPPED)
    sup1._tasks[task.task_id].cancel()
    await asyncio.gather(*sup1._tasks.values(), return_exceptions=True)

    # New Supervisor recovers same task from checkpointer:
    # - Does NOT call get_snapshot again (resumes from saved_cursor)
    # - Restores confirm timer from card.expires_at, which expires the card & removes cart item
    sup2 = Supervisor(checkpointer=saver)
    restored = await sup2.recover([(task, "acc-res", fp)])
    assert len(restored) == 1
    assert fp.snapshot_calls == 1

    # Wait for restored confirm timeout (~1s) to clear card and clean up cart
    deadline = asyncio.get_running_loop().time() + 3.0
    while asyncio.get_running_loop().time() < deadline:
        cur = await sup2.get_state(task.task_id)
        if cur and cur["card"] is None and not fp.my_cart:
            break
        await asyncio.sleep(0.05)

    cur = await sup2.get_state(task.task_id)
    assert cur is not None
    assert cur["sse_cursor"] == saved_cursor
    assert cur["card"] is None
    assert fp.my_cart == {}
    assert (datetime.now(UTC) - base_now).total_seconds() < 5.0
    await sup2.stop_all()


async def test_shutdown_keeps_running_tasks_for_recovery():
    """Stopping the process (deploy, restart) is not the user pressing Stop."""
    fp = FakePlatform()
    saver = MemorySaver(serde=make_serde())
    task = make_task("t_shutdown")
    sup = Supervisor(checkpointer=saver)
    await (await sup.start(task, account_id="acc", client=fp)).wait_idle()

    await sup.stop_all()
    state = await sup.get_state(task.task_id)
    assert not state.get("stopped") and state["status"] != TaskState.ENDED
    assert sup.active_count() == 0

    sup2 = Supervisor(checkpointer=saver)
    assert len(await sup2.recover([(task, "acc", fp)])) == 1
    await sup2.stop_all()


async def test_an_unexpected_error_in_one_turn_does_not_kill_the_task():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_error")
    worker = await sup.start(task, account_id="acc", client=fp)
    await worker.wait_idle()

    real = worker.graph.ainvoke
    calls = 0

    async def fails_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("payload the models did not expect")
        return await real(*args, **kwargs)

    worker.graph.ainvoke = fails_once
    await sup.submit_user_action(task.task_id, {"type": "USER_ANSWERED", "question_id": "x", "answer": "yes"})
    await worker.wait_idle()
    assert sup.active_count() == 1

    await sup.submit_user_action(task.task_id, {"type": "USER_STOPPED"})
    await sup.wait(task.task_id)
    assert (await sup.get_state(task.task_id))["status"] == TaskState.ENDED


async def test_a_turn_that_always_fails_does_not_spin():
    """An overdue timer whose turn keeps raising is rescheduled at once; the worker must pause between tries."""
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_spin", deadline_at=datetime.now(UTC) + timedelta(milliseconds=300))
    worker = await sup.start(task, account_id="acc", client=fp)
    await worker.wait_idle()
    calls = 0

    async def always_fails(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise ValueError("broken turn")

    worker.graph.ainvoke = always_fails
    await asyncio.sleep(2.0)
    assert 1 <= calls <= 6
    await sup.stop_all()


async def test_a_stop_pressed_just_before_shutdown_is_applied():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_drain")
    await (await sup.start(task, account_id="acc", client=fp)).wait_idle()
    await sup.submit_user_action(task.task_id, {"type": "USER_STOPPED"})
    await sup.stop_all()
    assert (await sup.get_state(task.task_id))["status"] == TaskState.ENDED


async def test_a_stop_whose_turn_fails_is_retried_not_dropped():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_stop_retry")
    worker = await sup.start(task, account_id="acc", client=fp)
    await worker.wait_idle()
    real, calls = worker.graph.ainvoke, 0

    async def fails_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("checkpoint write failed")
        return await real(*args, **kwargs)

    worker.graph.ainvoke = fails_once
    await sup.submit_user_action(task.task_id, {"type": "USER_STOPPED"})
    await sup.wait(task.task_id, timeout=5)
    assert (await sup.get_state(task.task_id))["status"] == TaskState.ENDED


async def test_a_stop_that_cannot_be_applied_is_still_saved_as_stopped():
    """Otherwise startup recovery would resume a task the user stopped."""
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_stop_broken")
    worker = await sup.start(task, account_id="acc", client=fp)
    await worker.wait_idle()

    async def always_fails(*args, **kwargs):
        raise ValueError("graph broken")

    worker.graph.ainvoke = always_fails
    await sup.submit_user_action(task.task_id, {"type": "USER_STOPPED"})
    await sup.wait(task.task_id, timeout=10)
    state = await sup.get_state(task.task_id)
    assert state["stopped"] is True and state["status"] == TaskState.ENDED


async def test_a_failed_stop_with_an_order_in_flight_keeps_reconciling():
    fp = FakePlatform()
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_stop_ordering")
    worker = await sup.start(task, account_id="acc", client=fp)
    await worker.wait_idle()
    await worker.graph.aupdate_state(worker.config, {"status": TaskState.ORDERING, "pending_order": {
        "operation_id": "order:t_stop_ordering:1", "live_id": task.live_id, "items": [], "voucher_code": None,
        "payment_method": "COD", "expected_total": 1}}, as_node="act")

    async def always_fails(*args, **kwargs):
        raise ValueError("graph broken")

    worker.graph.ainvoke = always_fails
    await sup.submit_user_action(task.task_id, {"type": "USER_STOPPED"})
    await asyncio.sleep(4.5)
    state = await sup.get_state(task.task_id)
    assert state["stopped"] is True and state["pending_order"] is not None
    assert sup.active_count() == 1  # still alive, so ORDER_RETRY keeps checking the order
    await sup.stop_all()
