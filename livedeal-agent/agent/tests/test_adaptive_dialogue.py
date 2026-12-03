"""Tests for Phase 4.6 & Phase 5 (Tasks 5.2, 5.3): adaptive dialogue node, event-triggered planner, coalescing, replan <= 1, retry timers."""
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from livedeal.context import PLAN_DIALOGUE_PROMPT_ID
from livedeal.gateway import ASK_SELLER_PROMPT_ID, ActionResult, ToolGateway
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import (
    CartItem,
    InboxItem,
    Question,
    SellerSpeech,
    ShoppingTask,
    TaskState,
    Voucher,
)
from livedeal.perception import UNDERSTAND_PROMPT_ID
from livedeal.platform_client import PlatformError
from livedeal.runtime import Supervisor
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
K1_ID = "a1000000-0000-4000-8000-000000000001"
AF700_ID = "a1000000-0000-4000-8000-000000000004"


class _Clock:
    def __init__(self, start: datetime = T0):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class _TraceSpy:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def log(self, task_id, node, reason_code, evidence, data, latency_ms):
        self.rows.append({
            "task_id": task_id,
            "node": node,
            "reason_code": reason_code,
            "evidence": list(evidence),
            "data": dict(data),
        })


def _task(
    task_id: str = "t_ad",
    *,
    specs: list[dict] | None = None,
    ask_seller: bool = True,
    interactive: bool = False,
    close_mode: str = "confirm_first",
    max_total: int = 1_500_000,
    max_questions: int = 3,
    target_lp: str | None = None,
) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": LIVE_ID,
        "shopId": "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e",
        "product": {
            "query": "nồi chiên không dầu",
            "category": "noi_chien_khong_dau",
            "targetLiveProductId": target_lp,
        },
        "hard": {
            "maxTotalVnd": max_total,
            "specs": specs
            if specs is not None
            else [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": close_mode,
        "permissions": {"askSeller": ask_seller, "addToCart": True, "placeOrder": True},
        "limits": {"maxQuestions": max_questions, "questionCooldownS": 30, "replyTimeoutS": 60, "confirmTimeoutS": 300},
        "interactiveMode": interactive,
    })


def _af700_item(*, pinned: bool = False, attrs: dict | None = None) -> CartItem:
    return CartItem(
        live_product_id=AF700_ID,
        product_id="p-af700",
        name="Nồi chiên không dầu AF-700",
        category="noi_chien_khong_dau",
        attributes=attrs or {},
        price=1_450_000,
        original_price=1_650_000,
        stock=5,
        is_pinned=pinned,
        version=1,
    )


# --- Task 4.6 ---

async def test_adaptive_applies_verified_turn():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    trace = _TraceSpy()
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask cap"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
        UNDERSTAND_PROMPT_ID: {
            "acts": [{"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5.5, "unit": "lít", "quote": "5,5 lít", "speech_ids": ["s1"]}],
            "next_action": None,
        },
    })
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, trace=trace, now=clock, speech_needs_confirm=False, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    task = _task("t_ad_ver")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["status"] == TaskState.WAITING_REPLY and len(fp.comments) == 1

    clock.advance(10)
    sp = SellerSpeech(speech_id="s1", text="con này 5,5 lít nha em", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)
    assert s1["card"] is not None and s1["card"].live_product_id == AF500_ID
    assert any(f.value == 5.5 and f.status == "verified" for f in s1["facts"])

    # Verify required Build-First tracing events are present and contain no budget leak
    reasons = [r["reason_code"] for r in trace.rows]
    for needed in ("SPEECH", "DIALOGUE_CONTEXT", "UNDERSTOOD", "DIALOGUE_PROPOSED", "DIALOGUE_OUTCOME"):
        assert needed in reasons
    ctx_rows = [r["data"].get("context", "") for r in trace.rows if r["reason_code"] == "DIALOGUE_CONTEXT"]
    assert all("1500000" not in c and "1.500.000" not in c for c in ctx_rows)


# --- Task 5.2 (all 10 tests) ---

async def test_speech_turn_uses_the_action_proposed_with_the_understanding():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "initial wait"},
        UNDERSTAND_PROMPT_ID: {
            "acts": [{"kind": "approx", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 5, "unit": "lít", "quote": "tầm 5 lít", "speech_ids": ["s1"]}],
            "next_action": {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "clarify", "reason": "ask exact"},
        },
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, cho mình hỏi chính xác Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_one_call")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    llm.calls.clear()

    clock.advance(10)
    sp = SellerSpeech(speech_id="s1", text="con này tầm 5 lít nha", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)
    assert s1["status"] == TaskState.WAITING_REPLY
    assert s1["questions"][-1].kind == "clarify"
    # Exactly 1 understanding call before composer (0 planner calls!)
    prompt_ids = [c["prompt_id"] for c in llm.calls]
    assert prompt_ids == [UNDERSTAND_PROMPT_ID, ASK_SELLER_PROMPT_ID]


async def test_pin_change_into_space_triggers_one_planner_call():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)  # K1 pinned initially (wrong category)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "pinned now"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_pin_in")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert [c["prompt_id"] for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID] == []

    clock.advance(5)
    evs = fp.pin(AF500_ID)
    for ev in evs:
        await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    planner_calls = [c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]
    assert len(planner_calls) == 1
    assert len(fp.comments) == 1


async def test_out_of_stock_of_the_asked_item_triggers_replanning():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)

    def _llm_fn(prompt_id, _sys, user, _schema):
        if prompt_id == ASK_SELLER_PROMPT_ID:
            return {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"}
        if prompt_id == PLAN_DIALOGUE_PROMPT_ID:
            if "drop_question" in user and "[AVAILABLE] ask_seller:" not in user:
                import re
                m = re.search(r"question_id=(q_[a-f0-9]+)", user)
                assert m is not None
                return {"type": "drop_question", "question_id": m.group(1), "reason": "item sold out"}
            return {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask"}
        return {}

    llm = FakeLlm(_llm_fn)
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_oos_drop")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["questions"][0].status == "waiting"

    # AF500 sells out -> triggers planner -> proposes drop_question -> question marked timeout
    clock.advance(5)
    ev = fp.update_item(AF500_ID, stock=0)
    s1 = await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    assert s1["questions"][0].status == "timeout"
    assert s1["status"] == TaskState.WATCHING


async def test_new_permission_triggers_replanning():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "now allowed"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_new_perm", ask_seller=False)
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["status"] == TaskState.ASKING_USER
    qid = s0["user_question"]["question_id"]

    clock.advance(5)
    s1 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_ANSWERED", "question_id": qid, "answer": "yes", "grant_permission": "ask_seller"}, received_at=clock())},
        cfg,
    )
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == 1
    assert len(fp.comments) == 1
    assert s1["status"] == TaskState.WAITING_REPLY


async def test_price_or_voucher_event_does_not_call_the_planner():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_no_pv_plan")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    llm.calls.clear()

    clock.advance(5)
    ev_price = fp.update_item(AF500_ID, price=1_490_000)
    await graph.ainvoke({"item": InboxItem(kind="event", payload=ev_price, received_at=clock())}, cfg)

    v = Voucher(
        voucher_id="v_new", code="FLASH100K", type="FixedAmount", value=100_000, max_value=None,
        min_order_amount=500_000, starts_at=clock() - timedelta(seconds=1), ends_at=clock() + timedelta(hours=1),
        remaining=10, livestream_id=LIVE_ID,
    )
    ev_v = fp.start_voucher(v)
    s2 = await graph.ainvoke({"item": InboxItem(kind="event", payload=ev_v, received_at=clock())}, cfg)

    assert [c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID] == []
    assert s2["decision"].reason_code == "PLAN_UNCHANGED"


async def test_pin_flapping_burst_calls_the_planner_once():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.add_item(_af700_item(pinned=False))
    pending = [0]
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "planned once"},
    })
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive", inbox_pending=lambda: pending[0]),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    task = _task("t_flap")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    llm.calls.clear()

    # Simulate 4 pin events arriving back-to-back while inbox still has queued events
    burst_events = []
    burst_events.extend(fp.pin(AF500_ID))
    burst_events.extend(fp.pin(AF700_ID))
    burst_events.extend(fp.pin(AF500_ID))
    burst_events.extend(fp.pin(AF700_ID))

    for idx, ev in enumerate(burst_events):
        pending[0] = len(burst_events) - 1 - idx
        clock.advance(0.5)
        await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)

    planner_calls = [c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]
    assert len(planner_calls) == 1


async def test_question_timeout_calls_the_planner_once():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "1st"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "reask_with_name", "reason": "reask"},
        ],
        ASK_SELLER_PROMPT_ID: [
            {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
            {"question": "Shop ơi, cho mình hỏi lại riêng Nồi AF-500 dung tích bao nhiêu lít ạ?"},
        ],
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_q_to")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    qid = s0["questions"][0].question_id
    llm.calls.clear()

    clock.advance(61)
    s1 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "QUESTION_TIMEOUT", "question_id": qid}, received_at=clock())},
        cfg,
    )
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == 1
    assert len(s1["questions"]) == 2 and s1["questions"][1].kind == "reask_with_name"


async def test_planner_failure_falls_back_to_legacy():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({PLAN_DIALOGUE_PROMPT_ID: None})  # planner fails -> legacy fallback asks seller with fallback template
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_plan_fail")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert len(fp.comments) == 1
    assert s0["status"] == TaskState.WAITING_REPLY


async def test_no_trigger_keeps_the_current_plan():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask"},
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_keep_plan")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["questions"][0].status == "waiting"
    llm.calls.clear()

    clock.advance(5)
    ev = fp.update_item(K1_ID, stock=9)  # unrelated item
    s1 = await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    assert s1["decision"].reason_code == "PLAN_UNCHANGED"
    assert s1["questions"][0].status == "waiting"
    assert llm.calls == []


async def test_llm_picks_the_attribute_and_product_within_space():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.add_item(_af700_item(pinned=True))
    # AF500 is allowed_unpinned, AF700 is pinned; both missing capacity_liter & warranty_months.
    # Planner explicitly chooses the 2nd attribute (warranty_months) on AF500 instead of pinned AF700's 1st attr!
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {
            "type": "ask_seller",
            "live_product_id": AF500_ID,
            "attributes": ["warranty_months"],
            "intent": "ask",
            "reason": "check warranty on allowed item",
        },
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 bảo hành mấy tháng ạ?"},
    })
    specs = [
        {"key": "capacity_liter", "op": ">=", "value": 5},
        {"key": "warranty_months", "op": ">=", "value": 12},
    ]
    task = _task("t_pick_attr_prod", specs=specs, interactive=True)
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    st0 = initial_state(task)
    st0["allowed_unpinned_ids"] = [AF500_ID]
    s0 = await graph.ainvoke({**st0, "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert len(s0["questions"]) == 1
    assert s0["questions"][0].live_product_id == AF500_ID
    assert s0["questions"][0].attribute == "warranty_months"


# --- Task 5.3 (all 12 tests) ---

async def test_validator_rejection_triggers_one_replan_with_fresh_context():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "wait", "wait_s": 0, "reason": "initial"},
            # Replan response after validator rejects K1 (not in space)
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "valid replan"},
        ],
        UNDERSTAND_PROMPT_ID: {
            "acts": [],
            # Invalid proposal: K1 is not in space!
            "next_action": {"type": "ask_seller", "live_product_id": K1_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "wrong item"},
        },
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_val_replan")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    llm.calls.clear()

    clock.advance(10)
    sp = SellerSpeech(speech_id="s1", text="nồi AF-500 hôm nay đẹp lắm", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)

    understanding_calls = [c for c in llm.calls if c["prompt_id"] == UNDERSTAND_PROMPT_ID]
    planner_calls = [c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]
    assert len(understanding_calls) == 1
    assert len(planner_calls) == 1
    assert planner_calls[0]["user"] != understanding_calls[0]["user"]
    assert "NOT_IN_SPACE" in planner_calls[0]["user"]
    assert len(fp.comments) == 1 and s1["replans_this_turn"] == 1


async def test_gateway_rejection_triggers_one_replan_then_turn_ends():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try ask"},
            {"type": "wait", "wait_s": 10, "reason": "wait after gateway reject"},
        ],
    })

    class RejectingGateway(ToolGateway):
        async def ask_seller(self, state, item, attribute, **kw):
            return ActionResult(status="REJECTED", code="ITEM_NOT_PINNED"), {}

    gw = RejectingGateway(fp, llm=llm, now=clock)
    graph = build_graph(GraphDeps(client=fp, llm=llm, gateway=gw, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_gw_replan")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    planner_calls = [c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]
    assert len(planner_calls) == 2
    assert "ITEM_NOT_PINNED" in planner_calls[1]["user"]
    assert s0["replans_this_turn"] == 1
    assert s0["decision"].reason_code == "PLANNED_WAIT"


async def test_replan_never_reuses_the_old_proposal():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "wait", "wait_s": 0, "reason": "init"},
            {"type": "wait", "wait_s": 5, "reason": "fresh replan"},
        ],
        UNDERSTAND_PROMPT_ID: {
            "acts": [],
            "next_action": {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "from understand"},
        },
    })

    class RejectOnceGateway(ToolGateway):
        async def ask_seller(self, state, item, attribute, **kw):
            return ActionResult(status="REJECTED", code="COOLDOWN_ACTIVE", retry_after_s=15), {}

    gw = RejectOnceGateway(fp, llm=llm, now=clock)
    graph = build_graph(GraphDeps(client=fp, llm=llm, gateway=gw, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_no_reuse")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    llm.calls.clear()

    clock.advance(10)
    sp = SellerSpeech(speech_id="s1", text="nồi AF-500 đẹp nha", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)
    assert s1["proposed_action"] is None
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == 1
    assert s1["decision"].reason_code == "PLANNED_WAIT"


async def test_second_rejection_ends_the_turn_with_wait_and_outcome():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": K1_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "bad 1"},
            {"type": "ask_seller", "live_product_id": K1_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "bad 2"},
            {"type": "wait", "wait_s": 0, "reason": "should never reach 3rd"},
        ],
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_2nd_rej")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == 2
    assert s0["decision"].action == "WAIT" and s0["decision"].reason_code == "ACTION_REJECTED"
    assert s0["decision"].data.get("outcome") is not None
    assert len(s0["last_outcomes"]) == 2


async def test_cooldown_rejection_schedules_retry_at_the_given_second():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try"},
            {"type": "wait", "wait_s": 0, "reason": "ok wait for cooldown"},
        ],
    })

    class CooldownGateway(ToolGateway):
        async def ask_seller(self, state, item, attribute, **kw):
            return ActionResult(status="REJECTED", code="COOLDOWN_ACTIVE", retry_after_s=18), {}

    gw = CooldownGateway(fp, llm=llm, now=clock)
    graph = build_graph(GraphDeps(client=fp, llm=llm, gateway=gw, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_cd_sched")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["next_dialogue_at"] == (T0 + timedelta(seconds=18)).isoformat()


async def test_retry_timer_is_cancelled_when_the_action_leaves_the_space():
    now = datetime.now(UTC)
    fp = FakePlatform(now=lambda: datetime.now(UTC))
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "wait", "wait_s": 20, "reason": "wait 20s"},
        ],
    })
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=llm, dialogue_mode="adaptive")
    task = _task("t_cancel_timer")
    worker = await sup.start(task, account_id="acc-ct", client=fp)
    await worker.wait_idle()
    assert "dialogue" in worker._timers

    # Unpin AF500 (pin K1 instead) -> AF500 leaves ActionSpace -> dialogue retry timer cancelled!
    fp.pin(K1_ID)
    await asyncio.sleep(0.05)
    await worker.wait_idle()
    assert "dialogue" not in worker._timers
    await sup.stop_all()


async def test_transient_block_is_reconsidered_after_pin_changes_back():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    calls = 0

    class FlakyPinGateway(ToolGateway):
        async def ask_seller(self, state, item, attribute, **kw):
            nonlocal calls
            calls += 1
            if calls == 1:
                return ActionResult(status="REJECTED", code="ITEM_NOT_PINNED"), {}
            return await super().ask_seller(state, item, attribute, **kw)

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "1"},
            {"type": "wait", "wait_s": 0, "reason": "wait"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "retry after pin back"},
        ],
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    gw = FlakyPinGateway(fp, llm=llm, now=clock)
    graph = build_graph(GraphDeps(client=fp, llm=llm, gateway=gw, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_pin_back")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert f"ask_seller:{AF500_ID}:capacity_liter" in s0["blocked_actions"]

    # Pin switches to K1, then back to AF500 -> on_change pinned block clears and ask succeeds
    for ev in fp.pin(K1_ID):
        clock.advance(2)
        await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    for ev in fp.pin(AF500_ID):
        clock.advance(2)
        await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    assert len(fp.comments) == 1


async def test_permanent_rejection_is_never_retried():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    gw_calls = 0

    class MaxQGateway(ToolGateway):
        async def ask_seller(self, state, item, attribute, **kw):
            nonlocal gw_calls
            gw_calls += 1
            return ActionResult(status="REJECTED", code="MAX_QUESTIONS_REACHED"), {}

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "re-try blocked"},
        ],
    })
    gw = MaxQGateway(fp, llm=llm, now=clock)
    graph = build_graph(GraphDeps(client=fp, llm=llm, gateway=gw, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_perm_block")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert gw_calls == 1
    assert s0["blocked_actions"][f"ask_seller:{AF500_ID}:capacity_liter"]["retry"] == "permanent"
    assert s0["next_dialogue_at"] is None


async def test_permission_denied_is_reported_once_not_retried():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    gw_calls = 0

    class PermDeniedGateway(ToolGateway):
        async def ask_seller(self, state, item, attribute, **kw):
            nonlocal gw_calls
            gw_calls += 1
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "retry denied"},
        ],
    })
    gw = PermDeniedGateway(fp, llm=llm, now=clock)
    graph = build_graph(GraphDeps(client=fp, llm=llm, gateway=gw, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_perm_den")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert gw_calls == 1
    assert s0["blocked_actions"][f"ask_seller:{AF500_ID}:capacity_liter"]["clears_on"] == ["permission:ask_seller"]
    assert s0["next_dialogue_at"] is None


async def test_pending_transcript_retries_without_repinning():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    ask = {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"]}
    pending = True
    deps = GraphDeps(client=fp, llm=FakeLlm({PLAN_DIALOGUE_PROMPT_ID: ask}), now=clock,
                     dialogue_mode="adaptive", transcript_pending=lambda _: pending)
    graph = build_graph(deps, checkpointer=MemorySaver(serde=make_serde()))
    task = _task("pending_transcript")
    cfg = {"configurable": {"thread_id": task.task_id}}
    update = {**initial_state(task), "item": InboxItem(kind="snapshot", payload=await fp.get_snapshot(LIVE_ID), received_at=clock())}
    for _ in range(4):
        state = await graph.ainvoke(update, cfg)
        outcome = state["blocked_actions"][f"ask_seller:{AF500_ID}:capacity_liter"]
        assert (outcome["code"], outcome["source"], outcome["retry"]) == ("CONTEXT_CHANGED", "gateway", "transient")
        assert state["next_dialogue_at"] == (clock() + timedelta(seconds=1)).isoformat()
        assert not fp.comments
        clock.advance(1)
        update = {"item": InboxItem(kind="timer", payload={"type": "DIALOGUE_RETRY"}, received_at=clock())}
    pending = False
    await graph.ainvoke(update, cfg)
    assert len(fp.comments) == 1


async def test_platform_rate_limit_retries_twice_then_waits_for_change():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    fp.comment_side_effects = [
        PlatformError("RATE_LIMITED", 429),
        PlatformError("RATE_LIMITED", 429),
        PlatformError("RATE_LIMITED", 429),
    ]
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try 1"},
            {"type": "wait", "wait_s": 0, "reason": "wait after 1"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try 2"},
            {"type": "wait", "wait_s": 0, "reason": "wait after 2"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "try 3"},
            {"type": "wait", "wait_s": 0, "reason": "wait after 3"},
        ],
        ASK_SELLER_PROMPT_ID: [
            {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
            {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
            {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
        ],
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_rl3")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    # Attempt 1 -> transient 5s
    s1 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    ak = f"ask_seller:{AF500_ID}:capacity_liter"
    assert s1["blocked_actions"][ak]["retry"] == "transient"
    assert s1["next_dialogue_at"] == (T0 + timedelta(seconds=5)).isoformat()

    # Attempt 2 (after 5s DIALOGUE_RETRY) -> transient 5s
    clock.advance(5)
    s2 = await graph.ainvoke({"item": InboxItem(kind="timer", payload={"type": "DIALOGUE_RETRY"}, received_at=clock())}, cfg)
    assert s2["blocked_actions"][ak]["retry"] == "transient"
    assert s2["next_dialogue_at"] == (T0 + timedelta(seconds=10)).isoformat()

    # Attempt 3 (after 5s DIALOGUE_RETRY) -> promoted to on_change ["space"], next_dialogue_at is None!
    clock.advance(5)
    s3 = await graph.ainvoke({"item": InboxItem(kind="timer", payload={"type": "DIALOGUE_RETRY"}, received_at=clock())}, cfg)
    assert s3["blocked_actions"][ak]["retry"] == "on_change"
    assert s3["blocked_actions"][ak]["clears_on"] == ["space"]
    assert s3["next_dialogue_at"] is None


async def test_turn_never_exceeds_four_llm_calls():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    fp.comment_side_effects = [PlatformError("RATE_LIMITED", 429)]
    specs = [
        {"key": "capacity_liter", "op": ">=", "value": 5},
        {"key": "warranty_months", "op": ">=", "value": 12},
    ]
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "wait", "wait_s": 0, "reason": "init"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["warranty_months"], "intent": "ask", "reason": "replan"},
        ],
        UNDERSTAND_PROMPT_ID: {
            "acts": [],
            "next_action": {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "1st"},
        },
        ASK_SELLER_PROMPT_ID: [
            {"question": "Shop ơi, Nồi AF-500 dung tích bao nhiêu lít ạ?"},
            {"question": "Shop ơi, Nồi AF-500 bảo hành mấy tháng ạ?"},
        ],
    })
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_cap4", specs=specs)
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    llm.calls.clear()

    # 1 understand + 1 composer (fails RATE_LIMITED) + 1 replan + 1 composer (succeeds) == 4 LLM calls max!
    clock.advance(10)
    sp = SellerSpeech(speech_id="s1", text="nồi AF-500 rất ngon", started_at=clock(), ended_at=clock() + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)
    assert len(llm.calls) <= 4
    assert s1["turn_llm_calls"] <= 4


async def test_order_path_refusals_do_not_reach_the_planner():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"attributes": {"capacity_liter": 5.5}, "price": 1_300_000}
    )
    fp.pin(AF500_ID)
    fp.order_side_effects = [PlatformError("PRICE_CHANGED", 409)]
    llm = FakeLlm({PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "should not be called"}})
    graph = build_graph(GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    task = _task("t_ord_no_plan", close_mode="auto_order")
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert "ORDER_REJECTED:PRICE_CHANGED" in s0["reasons"]
    assert [c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID] == []
