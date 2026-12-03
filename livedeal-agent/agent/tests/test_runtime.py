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


async def test_extended_question_timer_fires_at_new_deadline():
    from livedeal.models import Question

    fp = FakePlatform(now=lambda: datetime.now(UTC))
    fp.pin(AF500_ID)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    task = make_task("t_ext_q")
    task = task.model_copy(update={"limits": task.limits.model_copy(update={"reply_timeout_s": 1})})
    worker = await sup.start(task, account_id="acc-ext", client=fp)
    await worker.wait_idle()

    now = datetime.now(UTC)
    q = Question(
        question_id="q_ext",
        live_product_id=AF500_ID,
        attribute="capacity_liter",
        text="Shop ơi mấy lít?",
        asked_at=now,
        status="waiting",
        reply_deadline=now + timedelta(milliseconds=350),
        extended=True,
    )
    await worker.graph.aupdate_state(worker.config, {"questions": [q]}, as_node="act")
    st = await sup.get_state(task.task_id)
    worker._sync_timers(st)

    # Not yet timed out at 100ms, timed out after ~350ms
    await asyncio.sleep(0.1)
    st_mid = await sup.get_state(task.task_id)
    assert any(qq.question_id == "q_ext" and qq.status == "waiting" for qq in st_mid["questions"])

    deadline = asyncio.get_running_loop().time() + 1.5
    while asyncio.get_running_loop().time() < deadline:
        st_end = await sup.get_state(task.task_id)
        if any(qq.question_id == "q_ext" and qq.status == "timeout" for qq in st_end["questions"]):
            break
        await asyncio.sleep(0.03)
    st_end = await sup.get_state(task.task_id)
    assert any(qq.question_id == "q_ext" and qq.status == "timeout" for qq in st_end["questions"])
    await sup.stop_all()


async def test_supervisor_shares_one_listener_and_stt_per_live_id():
    """Two accounts hunting the same live_id must share 1 LiveKit room, 1 media token, and 1 STT call per utterance,
    fanning out speech to both tasks and keeping the channel alive until the last subscriber stops."""
    import struct
    from livedeal.listener import AudioChunk
    from livedeal.stt import FakeSpeechToText

    loud = struct.pack("<h", 4000) * 4800  # 300ms of voiced audio at 16kHz
    quiet = b"\x00\x00" * 11200  # 700ms silence (> 600ms VAD silence_ms)

    chunk_q: asyncio.Queue[AudioChunk | None] = asyncio.Queue()
    room_creations = 0

    class _ControlledRoom:
        async def connect_and_stream(self, token_info):
            while True:
                ch = await chunk_q.get()
                if ch is None:
                    return
                yield AudioChunk(
                    pcm=ch.pcm,
                    sample_rate=ch.sample_rate,
                    timestamp=ch.timestamp,
                    participant_identity=token_info.host_identity,
                )

        async def close(self):
            pass

    def room_factory():
        nonlocal room_creations
        room_creations += 1
        return _ControlledRoom()

    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    fp1 = FakePlatform(now=lambda: t0)
    fp2 = FakePlatform(now=lambda: t0)
    fp1.pin(AF500_ID)
    fp2.pin(AF500_ID)
    stt1 = FakeSpeechToText(["Con AF-500 này 5,5 lít nha"])
    stt2 = FakeSpeechToText(["Bảo hành 24 tháng nha em"])

    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), now=lambda: t0)
    w1 = await sup.start(make_task("t_share_1"), account_id="acc-s1", client=fp1, stt=stt1, room_factory=room_factory)
    w2 = await sup.start(make_task("t_share_2"), account_id="acc-s2", client=fp2, stt=stt2, room_factory=room_factory)
    await w1.wait_idle()
    await w2.wait_idle()

    # Wait until both workers have subscribed to the shared hub
    deadline = asyncio.get_running_loop().time() + 2.0
    while sup._audio_hub.subscriber_count(LIVE_ID) < 2 and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert sup._audio_hub.active_live_count() == 1
    assert sup._audio_hub.subscriber_count(LIVE_ID) == 2

    # Emit utterance #1 from host
    await chunk_q.put(AudioChunk(pcm=loud, sample_rate=16000, timestamp=t0 + timedelta(seconds=1), participant_identity="host_1"))
    await chunk_q.put(AudioChunk(pcm=quiet, sample_rate=16000, timestamp=t0 + timedelta(seconds=2), participant_identity="host_1"))

    deadline = asyncio.get_running_loop().time() + 3.0
    while asyncio.get_running_loop().time() < deadline:
        s1 = await sup.get_state("t_share_1")
        s2 = await sup.get_state("t_share_2")
        if (
            s1 and "Con AF-500 này 5,5 lít nha" in (s1.get("recent_speech") or [])
            and s2 and "Con AF-500 này 5,5 lít nha" in (s2.get("recent_speech") or [])
        ):
            break
        await asyncio.sleep(0.02)

    s1 = await sup.get_state("t_share_1")
    s2 = await sup.get_state("t_share_2")
    assert "Con AF-500 này 5,5 lít nha" in (s1.get("recent_speech") or [])
    assert "Con AF-500 này 5,5 lít nha" in (s2.get("recent_speech") or [])
    # Key savings + auth invariants: 1 shared room, 1 STT call across 2 buyers, AND each buyer verifies its own listen grant!
    assert room_creations == 1
    assert fp1.media_token_calls >= 1 and fp2.media_token_calls >= 1
    assert len(stt1.calls) + len(stt2.calls) == 1

    # Stop task 1 -> shared channel MUST keep running for task 2
    await sup.submit_user_action("t_share_1", {"type": "USER_STOPPED"})
    await sup.wait("t_share_1", timeout=3.0)
    assert sup._audio_hub.active_live_count() == 1
    assert sup._audio_hub.subscriber_count(LIVE_ID) == 1

    # Emit utterance #2 -> task 2 still receives it on the SAME shared room (still 1 room!)
    await chunk_q.put(AudioChunk(pcm=loud, sample_rate=16000, timestamp=t0 + timedelta(seconds=5), participant_identity="host_1"))
    await chunk_q.put(AudioChunk(pcm=quiet, sample_rate=16000, timestamp=t0 + timedelta(seconds=6), participant_identity="host_1"))

    deadline = asyncio.get_running_loop().time() + 3.0
    while asyncio.get_running_loop().time() < deadline:
        s2 = await sup.get_state("t_share_2")
        if s2 and any("24 tháng" in t for t in (s2.get("recent_speech") or [])):
            break
        await asyncio.sleep(0.02)
    s2 = await sup.get_state("t_share_2")
    assert any("24 tháng" in t for t in (s2.get("recent_speech") or []))
    assert room_creations == 1
    assert len(stt1.calls) + len(stt2.calls) == 2

    # Stop last subscriber -> hub tears down the channel cleanly
    await sup.submit_user_action("t_share_2", {"type": "USER_STOPPED"})
    await sup.wait("t_share_2", timeout=3.0)
    assert sup._audio_hub.active_live_count() == 0
    await sup.stop_all()


async def test_shared_listener_fails_over_media_token_and_isolates_watermarks():
    """When subscriber 1's grant is revoked on media token fetch, LiveAudioHub fails over to subscriber 2's grant;
    and mark_applied on one subscriber handle never clears another subscriber's unapplied watermark."""
    from livedeal.models import SellerSpeech
    from livedeal.runtime import LiveAudioHub
    from livedeal.stt import FakeSpeechToText

    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    fp_revoked = FakePlatform(now=lambda: t0)
    fp_revoked.revoked = True
    fp_ok = FakePlatform(now=lambda: t0)

    got_1: list[SellerSpeech] = []
    got_2: list[SellerSpeech] = []
    statuses_1: list[str] = []
    statuses_2: list[str] = []

    async def _collect_1(sp: SellerSpeech):
        got_1.append(sp)

    async def _collect_2(sp: SellerSpeech):
        got_2.append(sp)

    # First verify isolated watermarks directly via two active subscribers
    hub = LiveAudioHub(now=lambda: t0)

    class _IdleRoom:
        async def connect_and_stream(self, token_info):
            await asyncio.sleep(10)
            if False:
                yield None

    h1 = await hub.subscribe(
        live_id=LIVE_ID,
        task_id="t_wm_1",
        client=fp_revoked,
        stt=FakeSpeechToText(),
        room_factory=lambda: _IdleRoom(),
        on_speech=_collect_1,
        on_status=statuses_1.append,
        prompt_provider=lambda: None,
        trace=None,
        listen_started_at=t0,
        max_listen_minutes=60,
        segment_queue_max=8,
        stt_timeout_s=10.0,
    )
    h2 = await hub.subscribe(
        live_id=LIVE_ID,
        task_id="t_wm_2",
        client=fp_ok,
        stt=FakeSpeechToText(),
        room_factory=lambda: _IdleRoom(),
        on_speech=_collect_2,
        on_status=statuses_2.append,
        prompt_provider=lambda: None,
        trace=None,
        listen_started_at=t0,
        max_listen_minutes=60,
        segment_queue_max=8,
        stt_timeout_s=10.0,
    )
    # Wait for _SharedMediaClient failover from revoked fp_revoked -> fp_ok
    deadline = asyncio.get_running_loop().time() + 2.0
    while fp_ok.media_token_calls == 0 and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert fp_ok.media_token_calls == 1
    assert "stopped" in statuses_1
    assert hub.subscriber_count(LIVE_ID) == 1

    # Re-add a healthy second subscriber to test watermark isolation
    fp_ok2 = FakePlatform(now=lambda: t0)
    h3 = await hub.subscribe(
        live_id=LIVE_ID,
        task_id="t_wm_3",
        client=fp_ok2,
        stt=FakeSpeechToText(),
        room_factory=lambda: _IdleRoom(),
        on_speech=_collect_1,
        on_status=lambda _s: None,
        prompt_provider=lambda: None,
        trace=None,
        listen_started_at=t0,
        max_listen_minutes=60,
        segment_queue_max=8,
        stt_timeout_s=10.0,
    )
    ch = hub._channels[LIVE_ID]
    assert ch.listener is not None
    sp = SellerSpeech(speech_id="s1", text="5 lít", started_at=t0, ended_at=t0 + timedelta(seconds=1), epoch=ch.listener.epoch, seq=1)
    await ch._on_speech(sp)
    assert 1 in h2.progress().emitted
    assert 1 in h3.progress().emitted
    h2.mark_applied(ch.listener.epoch, 1)
    assert 1 not in h2.progress().emitted
    assert 1 in h3.progress().emitted  # isolated!
    await hub.stop_all()
    assert hub.active_live_count() == 0
