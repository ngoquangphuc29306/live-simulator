"""End-to-end graph and checkpoint tests covering Plan B Task B7 Step 2."""
import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.config import Settings
from livedeal.gateway import ASK_SELLER_PROMPT_ID, ToolGateway
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import InboxItem, SellerSpeech, ShoppingTask, TaskState, Voucher
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID
from livedeal.platform_client import PlatformError
from livedeal.runtime import Supervisor, open_postgres_checkpointer
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 11, 27, 9, 5, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"


class MutableClock:
    def __init__(self, start: datetime = T0):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def make_task(
    task_id: str = "task_demo",
    *,
    close_mode: str = "confirm_first",
    max_total: int = 1_500_000,
    deadline_at: datetime | None = None,
) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": LIVE_ID,
        "shopId": "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": max_total,
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": close_mode,
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
        "limits": {"maxQuestions": 3, "questionCooldownS": 30, "replyTimeoutS": 60, "confirmTimeoutS": 300},
        "deadlineAt": deadline_at.isoformat() if deadline_at else None,
    })


def live200k_voucher(now: datetime) -> Voucher:
    return Voucher(
        voucher_id="d1000000-0000-4000-8000-000000000001",
        code="LIVE200K",
        type="FixedAmount",
        value=200_000,
        max_value=None,
        min_order_amount=1_000_000,
        starts_at=now - timedelta(seconds=5),
        ends_at=now + timedelta(minutes=45),
        remaining=20,
        livestream_id=LIVE_ID,
        target_account_id=None,
        in_wallet=None,
    )


async def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        await asyncio.sleep(0.01)


async def test_demo_flow_reaches_ordered():
    """Full Spec Section 9 flow: snapshot -> pin AF-500 -> ask -> speech 5.5L -> wait 1.61M -> LIVE200K -> card 1.41M -> confirm -> ORDERED."""
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()  # Start with no vouchers, matching Spec Section 9
    llm = FakeLlm({
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, nồi AF-500 dung tích bao nhiêu lít ạ?"},
        EXTRACT_FACTS_PROMPT_ID: {
            "facts": [{
                "attribute": "capacity_liter",
                "value": 5.5,
                "unit": "lít",
                "quote": "con này năm phẩy năm lít nha",
                "certainty": "exact",
            }]
        },
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, now=clock, speech_needs_confirm=False)
    task = make_task("task_01J9")

    worker = await sup.start(task, account_id="acc-1", client=fp)
    await worker.wait_idle()

    # 1. Seller pins AF-500 -> Agent asks capacity
    clock.advance(10)
    fp.pin(AF500_ID)
    await _wait_until(lambda: len(fp.comments) == 1)
    await worker.wait_idle()
    st1 = await sup.get_state(task.task_id)
    assert st1["status"] == TaskState.WAITING_REPLY
    assert "AF-500" in fp.comments[0]["text"]

    # 2. Seller speaks 5.5L (past 3s pin window) -> PASS capacity, quote 1.61M > 1.5M -> waits
    speech_start = clock.advance(10)
    speech_end = clock.advance(2)
    await sup.submit_speech(
        task.task_id,
        SellerSpeech(speech_id="s_1", text="con này năm phẩy năm lít nha", started_at=speech_start, ended_at=speech_end),
    )
    await worker.wait_idle()
    st2 = await sup.get_state(task.task_id)
    assert st2["card"] is None
    assert st2["evaluations"][AF500_ID]["specs"]["capacity_liter"] == "PASS"
    assert st2["evaluations"][AF500_ID]["budget"] == "FAIL"
    assert st2["offers"][AF500_ID].quote.total == 1_610_000

    # 3. Seller launches LIVE200K -> Agent re-quotes 1.41M -> adds to cart -> confirmation card!
    clock.advance(5)
    fp.start_voucher(live200k_voucher(clock()))
    await _wait_until(lambda: len(fp.my_cart) == 1)
    await worker.wait_idle()
    st3 = await sup.get_state(task.task_id)
    assert st3["status"] == TaskState.AWAITING_CONFIRMATION
    assert st3["card"] is not None
    assert st3["card"].total == 1_410_000
    assert st3["card"].offer.voucher_code == "LIVE200K"

    # 4. User confirms -> ORDERED with operationId order:task_01J9:1
    await sup.submit_user_action(task.task_id, {"type": "USER_CONFIRMED", "card_id": st3["card"].card_id})
    final = await sup.wait(task.task_id)
    assert final["status"] == TaskState.ORDERED
    assert final["order"]["total"] == 1_410_000
    assert final["order"]["operationId"] == "order:task_01J9:1"
    assert len(fp.orders_by_op) == 1


async def test_confirm_with_changed_total_makes_new_card():
    """If price/total changes before confirm (still within budget), do NOT place order — issue a new card (P5)."""
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), now=clock)
    task = make_task("t_changed", max_total=1_500_000)

    worker = await sup.start(task, account_id="acc-c", client=fp)
    await worker.wait_idle()
    st1 = await sup.get_state(task.task_id)
    assert st1["card"] is not None and st1["card"].total == 1_320_000
    old_card_id = st1["card"].card_id

    # Silently change price on platform (still <= 1.5M) WITHOUT delivering SSE event before confirm
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_400_000, "version": fp.items[AF500_ID].version + 1})

    await sup.submit_user_action(task.task_id, {"type": "USER_CONFIRMED", "card_id": old_card_id})
    await worker.wait_idle()
    st2 = await sup.get_state(task.task_id)
    assert st2["order"] is None
    assert fp.order_requests == []
    assert st2["status"] == TaskState.AWAITING_CONFIRMATION
    assert st2["card"] is not None
    assert st2["card"].card_id != old_card_id
    assert st2["card"].total == 1_420_000

    await sup.stop_all()


async def test_confirm_rechecks_constraints_and_expiry():
    """Expired card or invalidated constraint at confirm time must NOT place an order."""
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    task = make_task("t_exp_card", max_total=1_500_000)
    deps = GraphDeps(client=fp, now=clock)
    graph = build_graph(deps, checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}

    snap = await fp.get_snapshot(LIVE_ID)
    st = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert st["card"] is not None
    card_id = st["card"].card_id

    # Advance past card.expires_at (5 minutes) -> confirm must fail & NOT place order
    clock.advance(400)
    st_after_exp = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())},
        cfg,
    )
    assert st_after_exp["order"] is None
    assert fp.order_requests == []
    assert "CARD_EXPIRED" in st_after_exp["reasons"]

    # Now re-verify constraint failure: seller corrects capacity down to 4L -> confirm must NOT order
    clock2 = MutableClock(T0)
    fp2 = FakePlatform(now=clock2)
    fp2.vouchers.clear()
    fp2.items[AF500_ID] = fp2.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp2.pin(AF500_ID)
    llm = FakeLlm({
        EXTRACT_FACTS_PROMPT_ID: [
            {"facts": [{"attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "5,5 lít", "certainty": "exact"}]},
            {"facts": [{"attribute": "capacity_liter", "value": 4.0, "unit": "lít", "quote": "à nhầm 4 lít", "certainty": "exact"}]},
        ]
    })
    graph2 = build_graph(GraphDeps(client=fp2, llm=llm, now=clock2, speech_needs_confirm=False), checkpointer=MemorySaver(serde=make_serde()))
    cfg2 = {"configurable": {"thread_id": "t_constr"}}
    snap2 = await fp2.get_snapshot(LIVE_ID)
    s0 = await graph2.ainvoke({**initial_state(make_task("t_constr")), "item": InboxItem(kind="snapshot", payload=snap2, received_at=clock2())}, cfg2)
    clock2.advance(10)
    s1 = await graph2.ainvoke(
        {"item": InboxItem(kind="speech", payload=SellerSpeech(speech_id="sp1", text="5,5 lít", started_at=clock2(), ended_at=clock2() + timedelta(seconds=1)), received_at=clock2())},
        cfg2,
    )
    assert s1["card"] is not None
    cid2 = s1["card"].card_id

    # Seller corrects to 4L -> card invalidated; stale USER_CONFIRMED rejected
    clock2.advance(5)
    s2 = await graph2.ainvoke(
        {"item": InboxItem(kind="speech", payload=SellerSpeech(speech_id="sp2", text="à nhầm 4 lít", started_at=clock2(), ended_at=clock2() + timedelta(seconds=1)), received_at=clock2())},
        cfg2,
    )
    assert s2["card"] is None
    s3 = await graph2.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": cid2}, received_at=clock2())},
        cfg2,
    )
    assert s3["order"] is None and fp2.order_requests == []


async def test_stop_while_ordering_only_reconciles():
    """After stopping while ORDERING, Agent ONLY calls get_order_by_operation (up to 2 min), NEVER resends place_order."""
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    # First place_order times out before server commits
    fp.order_side_effects = [PlatformError("NETWORK_ERROR", 0)]

    task = make_task("t_stop_ord", close_mode="auto_order")
    deps = GraphDeps(client=fp, now=clock)
    graph = build_graph(deps, checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}

    snap = await fp.get_snapshot(LIVE_ID)
    s1 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s1["status"] == TaskState.ORDERING
    assert len(fp.order_requests) == 1

    # User stops task while ORDERING
    clock.advance(2)
    s2 = await graph.ainvoke({"item": InboxItem(kind="user", payload={"type": "USER_STOPPED"}, received_at=clock())}, cfg)
    assert s2["stopped"] is True and s2["status"] == TaskState.ORDERING

    # Retry within 2 minutes: reconciles ONLY (no second place_order!)
    clock.advance(30)
    s3 = await graph.ainvoke({"item": InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=clock())}, cfg)
    assert s3["status"] == TaskState.ORDERING
    assert len(fp.order_requests) == 1  # Still only the original call!

    # After >= 120 seconds: ends with ORDER_RESULT_UNKNOWN, still no resend
    clock.advance(100)
    s4 = await graph.ainvoke({"item": InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=clock())}, cfg)
    assert s4["status"] == TaskState.ENDED
    assert "ORDER_RESULT_UNKNOWN" in s4["reasons"]
    assert len(fp.order_requests) == 1


async def test_restart_in_ordering_resends_saved_request():
    """Restarting a TaskWorker from checkpoint while ORDERING resends the EXACT saved request."""
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    fp.order_side_effects = [PlatformError("NETWORK_ERROR", 0)]

    saver = MemorySaver(serde=make_serde())
    task = make_task("t_restart_ord", close_mode="auto_order")

    # Worker #1 prepares & fails with transient NETWORK_ERROR -> checkpointed in ORDERING
    g1 = build_graph(GraphDeps(client=fp, now=clock), checkpointer=saver)
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s1 = await g1.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s1["status"] == TaskState.ORDERING
    assert s1["pending_order"]["operation_id"] == "order:t_restart_ord:1"
    assert len(fp.order_requests) == 1

    # Simulate restart: brand new Supervisor + Worker sharing the same checkpointer
    sup2 = Supervisor(checkpointer=saver, order_retry_s=0.05, now=clock)
    await sup2.start(task, account_id="acc-r", client=fp)
    final = await sup2.wait(task.task_id)
    assert final["status"] == TaskState.ORDERED
    assert len(fp.order_requests) == 2
    assert fp.order_requests[0] == fp.order_requests[1]
    assert final["order"]["operationId"] == "order:t_restart_ord:1"


async def test_network_error_on_order_checks_by_operation_then_retries_same_id():
    """Covers both recovery branches: (1) order already committed on server -> reconcile finds it without resending; (2) not committed -> resends same operationId."""
    clock = MutableClock(T0)

    # Branch 1: server committed order then response was lost -> by-operation finds it!
    fp1 = FakePlatform(now=clock)
    fp1.vouchers.clear()
    fp1.items[AF500_ID] = fp1.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000, "is_pinned": True}
    )
    fp1.order_side_effects = ["CREATE_THEN_NETWORK_ERROR"]

    sup1 = Supervisor(checkpointer=MemorySaver(serde=make_serde()), order_retry_s=0.02, now=clock)
    t1 = make_task("t_committed", close_mode="auto_order")
    await sup1.start(t1, account_id="acc-1", client=fp1)
    f1 = await sup1.wait(t1.task_id)
    assert f1["status"] == TaskState.ORDERED
    assert len(fp1.order_requests) == 1  # Reconciled via by-operation, NO duplicate POST!
    assert len(fp1.orders_by_op) == 1

    # Branch 2: server did NOT commit -> by-operation returns None -> resends exact same operationId
    fp2 = FakePlatform(now=clock)
    fp2.vouchers.clear()
    fp2.items[AF500_ID] = fp2.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000, "is_pinned": True}
    )
    fp2.order_side_effects = [PlatformError("NETWORK_ERROR", 0)]

    sup2 = Supervisor(checkpointer=MemorySaver(serde=make_serde()), order_retry_s=0.02, now=clock)
    t2 = make_task("t_retry_same", close_mode="auto_order")
    await sup2.start(t2, account_id="acc-2", client=fp2)
    f2 = await sup2.wait(t2.task_id)
    assert f2["status"] == TaskState.ORDERED
    assert len(fp2.order_requests) == 2
    assert fp2.order_requests[0]["operation_id"] == fp2.order_requests[1]["operation_id"] == "order:t_retry_same:1"
    assert len(fp2.orders_by_op) == 1


async def test_price_changed_then_confirm_uses_next_attempt():
    """After definitive PRICE_CHANGED rejection on attempt 1, next confirmation uses order:{taskId}:2."""
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    # Simulate price jumping right between confirm's re-quote and place_order -> definitive PRICE_CHANGED
    fp.order_side_effects = [PlatformError("PRICE_CHANGED", 409, {"quote": {"total": 1_720_000}})]

    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), now=clock)
    task = make_task("t_next_att", close_mode="confirm_first", max_total=1_500_000)
    worker = await sup.start(task, account_id="acc-na", client=fp)
    await worker.wait_idle()

    st1 = await sup.get_state(task.task_id)
    assert st1["card"] is not None
    await sup.submit_user_action(task.task_id, {"type": "USER_CONFIRMED", "card_id": st1["card"].card_id})
    await worker.wait_idle()

    st2 = await sup.get_state(task.task_id)
    assert st2["order"] is None
    assert st2["order_attempt"] == 2
    assert fp.order_requests[0]["operation_id"] == "order:t_next_att:1"

    # Trigger price update back to 1.3M -> new card proposed -> confirm uses attempt 2
    fp.update_item(AF500_ID, price=1_300_000)
    target_cursor = fp.cursor
    await _wait_until(lambda: worker.get_committed_cursor() == target_cursor)
    await worker.wait_idle()
    st3 = await sup.get_state(task.task_id)
    assert st3["card"] is not None

    await sup.submit_user_action(task.task_id, {"type": "USER_CONFIRMED", "card_id": st3["card"].card_id})
    final = await sup.wait(task.task_id)
    assert final["status"] == TaskState.ORDERED
    assert final["order"]["operationId"] == "order:t_next_att:2"


async def test_duplicate_event_processed_once():
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    task = make_task("t_dup")
    graph = build_graph(GraphDeps(client=fp, now=clock), checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}

    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    ev = fp.pin(AF500_ID)[-1]
    s1 = await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    assert len(fp.comments) == 1
    assert ev.event_id in s1["seen_event_ids"]

    # Feed identical event a second time -> ignored, no extra side effects
    s2 = await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    assert s2["reasons"] == ["DUPLICATE_EVENT"]
    assert len(fp.comments) == 1


@pytest.mark.postgres
async def test_state_roundtrip_postgres():
    """Persists and restores full AgentState (Pydantic WorldModel, Facts, ConfirmCard, cursor) via AsyncPostgresSaver."""
    url = Settings().database_url
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    task = make_task(f"t_pg_{int(datetime.now(UTC).timestamp())}")

    async with open_postgres_checkpointer(url) as saver:
        graph = build_graph(GraphDeps(client=fp, now=clock), checkpointer=saver)
        cfg = {"configurable": {"thread_id": task.task_id}}
        snap = await fp.get_snapshot(LIVE_ID)
        await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

        # Read back with a fresh graph instance sharing the same Postgres checkpointer
        graph2 = build_graph(GraphDeps(client=fp, now=clock), checkpointer=saver)
        restored = await graph2.aget_state(cfg)
        assert restored and restored.values
        assert restored.values["sse_cursor"] == snap.cursor
        assert restored.values["card"] is not None
        assert restored.values["card"].total == 1_320_000
        assert restored.values["world"].pinned == AF500_ID


async def test_answering_no_to_a_permission_is_not_asked_again():
    fp = FakePlatform()
    task = make_task("t_decline")
    task = task.model_copy(update={"permissions": task.permissions.model_copy(update={"ask_seller": False})})
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    worker = await sup.start(task, account_id="acc-decline", client=fp)
    await worker.wait_idle()
    fp.pin(AF500_ID)
    for _ in range(300):
        asked = await sup.get_state(task.task_id)
        if asked["status"] == TaskState.ASKING_USER:
            break
        await asyncio.sleep(0.01)
    assert asked["status"] == TaskState.ASKING_USER

    # An answer to some other (older) question changes nothing.
    await sup.submit_user_action(task.task_id, {"type": "USER_ANSWERED", "question_id": "uq_old", "answer": "no",
                                                "grant_permission": None})
    await worker.wait_idle()
    stale = await sup.get_state(task.task_id)
    assert stale["user_question"] == asked["user_question"] and not stale.get("declined_permissions")

    await sup.submit_user_action(task.task_id, {
        "type": "USER_ANSWERED", "question_id": asked["user_question"]["question_id"], "answer": "no",
        "grant_permission": None})
    await worker.wait_idle()
    fp.pin(AF500_ID)
    await asyncio.sleep(0.3)
    await worker.wait_idle()
    after = await sup.get_state(task.task_id)
    assert after["user_question"] is None and after["status"] != TaskState.ASKING_USER
    assert fp.comments == []
    await sup.stop_all()


def _catalog_capacity(fp: FakePlatform, capacity: float) -> None:
    """A catalog edit: the attributes change, the live row's version does not."""
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"attributes": {"capacity_liter": capacity}})


@pytest.mark.parametrize("close_mode", ["confirm_first", "auto_order"])
async def test_catalog_change_before_ordering_stops_the_order(close_mode: str):
    clock = MutableClock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    task = make_task(f"t_catalog_{close_mode}", close_mode=close_mode)
    graph = build_graph(GraphDeps(client=fp, now=clock), checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    first = {**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}

    if close_mode == "auto_order":
        _catalog_capacity(fp, 4)
        st = await graph.ainvoke(first, cfg)
    else:
        st = await graph.ainvoke(first, cfg)
        card_id = st["card"].card_id
        _catalog_capacity(fp, 4)
        confirm = InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())
        st = await graph.ainvoke({"item": confirm}, cfg)

    assert fp.order_requests == []
    assert st["order"] is None and st["pending_order"] is None and st["card"] is None
    assert "CONSTRAINT_NO_LONGER_MET" in st["reasons"]
    assert st["world"].cart[AF500_ID].attributes["capacity_liter"] == 4
