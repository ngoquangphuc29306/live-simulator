"""Regression tests for Adaptive Seller Dialogue review fix list (2026-12-02)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from livedeal.constraints import evaluate as evaluate_constraints
from livedeal.context import PLAN_DIALOGUE_PROMPT_ID
from livedeal.gateway import ASK_SELLER_PROMPT_ID
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import (
    CartItem,
    InboxItem,
    Question,
    SellerSpeech,
    ShoppingTask,
    WorldModel,
)
from livedeal.perception import (
    BARE_NUMBER,
    UNDERSTAND_PROMPT_ID,
    UNIT_MISMATCH,
    SpeechAct,
    SpeechUnderstanding,
    verify_understanding,
)
import pytest
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
K1_ID = "a1000000-0000-4000-8000-000000000001"


class _Clock:
    def __init__(self, start: datetime = T0):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


def _world(pinned: str = AF500_ID) -> WorldModel:
    af500 = CartItem(
        live_product_id=AF500_ID,
        product_id="p_af500",
        name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau",
        attributes={},
        price=1_300_000,
        original_price=1_600_000,
        stock=5,
        is_pinned=(pinned == AF500_ID),
        version=1,
    )
    return WorldModel(
        cart={AF500_ID: af500},
        pinned=pinned,
        pinned_history=[(T0 - timedelta(seconds=30), pinned)],
        live_status="live",
    )


def _task(task_id: str = "t_rev", *, max_total: int = 1_500_000, min_liter: float = 5) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": LIVE_ID,
        "shopId": "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": max_total,
            "specs": [{"key": "capacity_liter", "op": ">=", "value": min_liter}],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
        "limits": {
            "maxQuestions": 3,
            "questionCooldownS": 30,
            "replyTimeoutS": 60,
            "confirmTimeoutS": 300,
            "maxLlmCalls": 30,
        },
    })


def _speech(text: str, *, sid: str = "s1", offset_s: float = 10.0, dur_s: float = 1.0, seq: int = 1) -> SellerSpeech:
    st = T0 + timedelta(seconds=offset_s)
    return SellerSpeech(
        speech_id=sid,
        text=text,
        started_at=st,
        ended_at=st + timedelta(seconds=dur_s),
        epoch="ep1",
        seq=seq,
    )


# ---------------------------------------------------------------------------
# P1 #1: Unit conversion strictly follows the (number, unit) pair in the quote
# ---------------------------------------------------------------------------


def test_item1_500_ml_with_llm_claiming_lit_converts_to_0_5_and_fails_ge_5():
    w = _world()
    sp = _speech("Nồi này dung tích 500 ml nha em")
    u = SpeechUnderstanding(
        acts=[
            SpeechAct(
                kind="assert",
                live_product_id=AF500_ID,
                attribute="capacity_liter",
                value=500,
                unit="lit",  # LLM lied / misstated unit as "lit" despite quote "500 ml"
                quote="500 ml",
                speech_ids=[sp.speech_id],
            )
        ]
    )
    res = verify_understanding(
        u,
        current=sp,
        world=w,
        speech_log=[],
        questions=[],
        facts=[],
        observations=[],
        now=sp.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    # Must NEVER produce 500 liters; if a fact is recorded, it MUST be 0.5 liters.
    for f in res.facts:
        assert f.value == 0.5
    ev = evaluate_constraints(_task(min_liter=5), w.cart[AF500_ID], res.facts, None)
    assert ev.specs["capacity_liter"] != "PASS"


def test_item1_5500_ml_converts_to_5_5_both_raw_and_preconverted():
    w = _world()
    sp = _speech("Nồi này 5500 ml nha em")
    for val, unit in [(5500, "ml"), (5500, "lit"), (5500, None), (5.5, "lít"), (5.5, None)]:
        u = SpeechUnderstanding(
            acts=[
                SpeechAct(
                    kind="assert",
                    live_product_id=AF500_ID,
                    attribute="capacity_liter",
                    value=val,
                    unit=unit,
                    quote="5500 ml",
                    speech_ids=[sp.speech_id],
                )
            ]
        )
        res = verify_understanding(
            u,
            current=sp,
            world=w,
            speech_log=[],
            questions=[],
            facts=[],
            observations=[],
            now=sp.ended_at,
            reply_timeout_s=60,
            speech_needs_confirm=False,
        )
        assert len(res.facts) == 1, f"failed for value={val}, unit={unit}: rejected={res.rejected}"
        assert res.facts[0].value == 5.5


# ---------------------------------------------------------------------------
# P1 #2: Bind each number to its own unit/attribute (reject money as spec)
# ---------------------------------------------------------------------------


def test_item2_price_number_in_same_quote_rejected_while_liter_number_accepted():
    w = _world()
    sp = _speech("Con AF-500 2 lit gia 5 trieu nha em")

    # Proposal claiming 5 liters from "2 lit gia 5 trieu" MUST be rejected
    u_bad = SpeechUnderstanding(
        acts=[
            SpeechAct(
                kind="assert",
                live_product_id=AF500_ID,
                attribute="capacity_liter",
                value=5,
                unit="lit",
                quote="2 lit gia 5 trieu",
                speech_ids=[sp.speech_id],
            )
        ]
    )
    res_bad = verify_understanding(
        u_bad,
        current=sp,
        world=w,
        speech_log=[],
        questions=[],
        facts=[],
        observations=[],
        now=sp.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert res_bad.facts == []
    assert any(code == UNIT_MISMATCH for _, code in res_bad.rejected)
    ev_bad = evaluate_constraints(_task(min_liter=5), w.cart[AF500_ID], res_bad.facts, None)
    assert ev_bad.specs["capacity_liter"] != "PASS"

    # Same transcript: proposal for 2 liters MUST be accepted (2 < 5 still fails >= 5)
    u_good = SpeechUnderstanding(
        acts=[
            SpeechAct(
                kind="assert",
                live_product_id=AF500_ID,
                attribute="capacity_liter",
                value=2,
                unit="lit",
                quote="2 lit gia 5 trieu",
                speech_ids=[sp.speech_id],
            )
        ]
    )
    res_good = verify_understanding(
        u_good,
        current=sp,
        world=w,
        speech_log=[],
        questions=[],
        facts=[],
        observations=[],
        now=sp.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert len(res_good.facts) == 1
    assert res_good.facts[0].value == 2.0
    ev_good = evaluate_constraints(_task(min_liter=5), w.cart[AF500_ID], res_good.facts, None)
    assert ev_good.specs["capacity_liter"] == "FAIL"


def test_item2_bare_number_exception_still_works_for_single_attr_question_only():
    w = _world()
    q_single = Question(
        question_id="q_cap",
        live_product_id=AF500_ID,
        attribute="capacity_liter",
        attributes=["capacity_liter"],
        text="Shop ơi Nồi AF-500 mấy lít ạ?",
        asked_at=T0,
        status="waiting",
    )
    # Single bare number answering a single-attribute question -> ACCEPTED
    sp_ok = _speech("6 nha em", offset_s=10.0)
    res_ok = verify_understanding(
        SpeechUnderstanding(
            acts=[
                SpeechAct(
                    kind="assert",
                    live_product_id=AF500_ID,
                    attribute="capacity_liter",
                    value=6,
                    quote="6",
                    speech_ids=[sp_ok.speech_id],
                    answers_question_id="q_cap",
                )
            ]
        ),
        current=sp_ok,
        world=w,
        speech_log=[],
        questions=[q_single],
        facts=[],
        observations=[],
        now=sp_ok.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert len(res_ok.facts) == 1 and res_ok.facts[0].value == 6.0

    # Price phrasing "giá 6 triệu" answering single-attribute question -> REJECTED
    sp_money = _speech("giá 6 triệu nha em", offset_s=12.0)
    res_money = verify_understanding(
        SpeechUnderstanding(
            acts=[
                SpeechAct(
                    kind="assert",
                    live_product_id=AF500_ID,
                    attribute="capacity_liter",
                    value=6,
                    quote="6",
                    speech_ids=[sp_money.speech_id],
                    answers_question_id="q_cap",
                )
            ]
        ),
        current=sp_money,
        world=w,
        speech_log=[],
        questions=[q_single],
        facts=[],
        observations=[],
        now=sp_money.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert res_money.facts == []
    assert any(code in (UNIT_MISMATCH, BARE_NUMBER) for _, code in res_money.rejected)


# ---------------------------------------------------------------------------
# P1 #3: Revoke stale observation questions & verify open observation by ID
# ---------------------------------------------------------------------------


async def test_item3_accepting_observation_after_speech_gap_creates_no_fact_or_order():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "wait", "wait_s": 0, "reason": "listen first"},
            {"type": "ask_buyer_observation", "observation_id": "__FILL__", "reason": "ask buyer"},
            {"type": "wait", "wait_s": 0, "reason": "wait"},
        ],
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [
                    {
                        "kind": "approx",
                        "live_product_id": AF500_ID,
                        "attribute": "capacity_liter",
                        "value": 5.5,
                        "unit": "lít",
                        "quote": "tầm 5,5 lít",
                        "speech_ids": ["s1"],
                    }
                ],
                "next_action": None,
            }
        ],
    })
    task = _task("t_item3_gap").model_copy(update={"interactive_mode": True})
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    # 1. Seller utters approx -> creates observation; ask_buyer_observation opens CONFIRM_APPROX_FACT question
    clock.advance(10)
    sp1 = SellerSpeech(speech_id="s1", text="tầm 5,5 lít nha em", started_at=clock(), ended_at=clock.advance(1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp1, received_at=clock())}, cfg)
    obs = s1["pending_approx"][0]
    obs_id = obs["observation_id"]
    # Open user_question directly as if planner selected ask_buyer_observation
    await graph.aupdate_state(
        cfg,
        {
            "user_question": {
                "question_id": "uq_approx_1",
                "reason_code": "CONFIRM_APPROX_FACT",
                "live_product_id": AF500_ID,
                "attribute": "capacity_liter",
                "data": {"observation": obs, "item_name": fp.items[AF500_ID].name},
                "asked_at": clock().isoformat(),
            },
            "status": "ASKING_USER",
        },
        as_node="act",
    )

    # 2. Speech gap occurs -> voids pending_approx AND MUST revoke the open CONFIRM_APPROX_FACT question!
    clock.advance(5)
    gap = SellerSpeech(
        speech_id="gap_1",
        text="",
        started_at=clock(),
        ended_at=clock.advance(2),
        epoch="ep1",
        seq=2,
        gap=True,
        gap_reason="DISCONNECTED",
    )
    s_gap = await graph.ainvoke({"item": InboxItem(kind="speech", payload=gap, received_at=clock())}, cfg)
    assert s_gap["pending_approx"] == []
    assert s_gap["user_question"] is None

    # 3. Buyer clicks "accept" on the old question -> MUST create 0 facts, 0 card, 0 orders
    clock.advance(1)
    s_ans = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_ANSWERED", "question_id": "uq_approx_1", "choice": "accept"},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert not any(f.source == "user_confirmed_speech" for f in s_ans["facts"])
    assert s_ans["card"] is None
    assert fp.orders_by_op == {}


async def test_item3_user_answered_checks_live_pending_approx_by_id_even_if_question_still_present():
    """Defense in depth: even if user_question still held a copy after pending_approx was emptied, USER_ANSWERED refuses."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    task = _task("t_item3_direct").model_copy(update={"interactive_mode": True})
    graph = build_graph(
        GraphDeps(client=fp, llm=FakeLlm(), now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    stale_obs = {
        "observation_id": "obs_gone",
        "live_product_id": AF500_ID,
        "attribute": "capacity_liter",
        "value": 5.5,
        "quote": "tầm 5,5 lít",
        "speech_id": "s1",
        "observed_at": clock().isoformat(),
    }
    await graph.aupdate_state(
        cfg,
        {
            "pending_approx": [],
            "user_question": {
                "question_id": "uq_stale_obs",
                "reason_code": "CONFIRM_APPROX_FACT",
                "live_product_id": AF500_ID,
                "attribute": "capacity_liter",
                "data": {"observation": stale_obs, "item_name": fp.items[AF500_ID].name},
                "asked_at": clock().isoformat(),
            },
            "status": "ASKING_USER",
        },
        as_node="act",
    )
    s_ans = await graph.ainvoke(
        {
            "item": InboxItem(
                kind="user",
                payload={"type": "USER_ANSWERED", "question_id": "uq_stale_obs", "choice": "accept"},
                received_at=clock(),
            )
        },
        cfg,
    )
    assert not any(f.source == "user_confirmed_speech" for f in s_ans["facts"])
    assert s_ans["card"] is None
    assert fp.orders_by_op == {}


@pytest.mark.parametrize("valid_quote", [True, False])
async def test_item3_negation_or_correction_revokes_open_approx_question_while_valid_obs_still_accepts(valid_quote):
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)
    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "wait"},
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [
                    {
                        "kind": "negate",
                        "live_product_id": AF500_ID,
                        "attribute": "capacity_liter",
                        "quote": "không phải 5,5 lít đâu" if valid_quote else "not in transcript",
                        "speech_ids": ["s2"],
                    }
                ],
                "next_action": None,
            }
        ],
    })
    task = _task("t_item3_neg").model_copy(update={"interactive_mode": True})
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    obs = {
        "observation_id": "obs_live_1",
        "live_product_id": AF500_ID,
        "attribute": "capacity_liter",
        "value": 5.5,
        "quote": "tầm 5,5 lít",
        "speech_id": "s1",
        "observed_at": clock().isoformat(),
    }
    await graph.aupdate_state(
        cfg,
        {
            "pending_approx": [obs],
            "user_question": {
                "question_id": "uq_neg_1",
                "reason_code": "CONFIRM_APPROX_FACT",
                "live_product_id": AF500_ID,
                "attribute": "capacity_liter",
                "data": {"observation": obs, "item_name": fp.items[AF500_ID].name},
                "asked_at": clock().isoformat(),
            },
            "status": "ASKING_USER",
        },
        as_node="act",
    )

    # Seller negates -> pending_approx dropped AND user_question revoked
    clock.advance(10)
    sp2 = SellerSpeech(speech_id="s2", text="không phải 5,5 lít đâu em ơi", started_at=clock(), ended_at=clock.advance(1), epoch="ep1", seq=2)
    s2 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp2, received_at=clock())}, cfg)
    assert s2["pending_approx"] == []
    assert s2["user_question"] is None

    # Accepting the revoked question creates no fact
    s_old = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_ANSWERED", "question_id": "uq_neg_1", "choice": "accept"}, received_at=clock())},
        cfg,
    )
    assert not any(f.source == "user_confirmed_speech" for f in s_old["facts"])

    # Valid open observation STILL works when accepted!
    valid_obs = {
        "observation_id": "obs_valid_2",
        "live_product_id": AF500_ID,
        "attribute": "capacity_liter",
        "value": 5.5,
        "quote": "tầm 5,5 lít",
        "speech_id": "s3",
        "observed_at": clock().isoformat(),
    }
    await graph.aupdate_state(
        cfg,
        {
            "pending_approx": [valid_obs],
            "user_question": {
                "question_id": "uq_valid_2",
                "reason_code": "CONFIRM_APPROX_FACT",
                "live_product_id": AF500_ID,
                "attribute": "capacity_liter",
                "data": {"observation": valid_obs, "item_name": fp.items[AF500_ID].name},
                "asked_at": clock().isoformat(),
            },
            "status": "ASKING_USER",
        },
        as_node="act",
    )
    s_ok = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_ANSWERED", "question_id": "uq_valid_2", "choice": "accept"}, received_at=clock())},
        cfg,
    )
    assert any(f.source == "user_confirmed_speech" and f.value == 5.5 for f in s_ok["facts"])
    assert s_ok["card"] is not None


# ---------------------------------------------------------------------------
# P1 #4: Revalidate card_id, expiry, and validity on BACKLOG_RECHECK
# ---------------------------------------------------------------------------


async def test_item4_expired_card_during_audio_catchup_places_zero_orders():
    """Exact reproduced bug: card expires at t=5s, buyer confirms at t=4s (audio lagging),
    audio catches up at t=7s and BACKLOG_RECHECK runs before CONFIRM_TIMEOUT -> MUST place 0 orders."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {"capacity_liter": 6.0}}
    )
    fp.pin(AF500_ID)
    watermark = [T0 + timedelta(seconds=1)]  # caught up to t=1

    task = _task("t_item4_exp").model_copy(
        update={"limits": _task().limits.model_copy(update={"confirm_timeout_s": 5})}
    )
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=FakeLlm(),
            now=clock,
            audio_mode="on",
            audio_watermark=lambda _s: watermark[0],
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["card"] is not None
    card_id = s0["card"].card_id
    assert s0["card"].expires_at == T0 + timedelta(seconds=5)

    # Buyer confirms at t=4s while audio watermark is stuck at t=1s -> gated
    clock.advance(4)
    s1 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())},
        cfg,
    )
    assert s1["gated_confirm"] is not None
    assert fp.orders_by_op == {}

    # At t=7s (card expired at t=5s!), audio catches up and BACKLOG_RECHECK arrives before CONFIRM_TIMEOUT
    clock.advance(3)
    watermark[0] = clock()
    s2 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "BACKLOG_RECHECK"}, received_at=clock())},
        cfg,
    )
    assert fp.orders_by_op == {}
    assert s2["gated_confirm"] is None
    assert s2["card"] is None


async def test_item4_replaced_card_during_audio_catchup_places_zero_orders():
    """Card C1 confirmed while audio lagged, then replaced by C2 -> BACKLOG_RECHECK must place 0 orders."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {"capacity_liter": 6.0}}
    )
    fp.pin(AF500_ID)
    watermark = [T0 + timedelta(seconds=1)]

    task = _task("t_item4_rep")
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=FakeLlm(),
            now=clock,
            audio_mode="on",
            audio_watermark=lambda _s: watermark[0],
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    c1 = s0["card"]
    assert c1 is not None

    # Confirm C1 while audio lags
    clock.advance(4)
    s1 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": c1.card_id}, received_at=clock())},
        cfg,
    )
    assert s1["gated_confirm"] is not None

    # Simulate card replaced by a newer card C2 (matching platform price drop) while stale gated_confirm exists
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_250_000, "version": fp.items[AF500_ID].version + 1})
    c2_quote = await fp.quote(LIVE_ID, [{"liveProductId": AF500_ID, "quantity": 1}])
    c2 = c1.model_copy(
        update={
            "card_id": "card_new_c2",
            "offer": c1.offer.model_copy(update={"quote": c2_quote}),
            "total": c2_quote.total,
        }
    )
    await graph.aupdate_state(cfg, {"card": c2, "quote_cache": {}}, as_node="act")

    clock.advance(3)
    watermark[0] = clock()
    s2 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "BACKLOG_RECHECK"}, received_at=clock())},
        cfg,
    )
    assert fp.orders_by_op == {}
    assert s2["gated_confirm"] is None
    assert s2["card"] is not None and s2["card"].card_id == "card_new_c2"


async def test_item4_valid_card_after_audio_catchup_places_exactly_one_order_and_keeps_reconcile():
    """Matching unexpired card after audio catch-up creates exactly 1 order; ORDER_RETRY reconcile by operationId stays intact."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(
        update={"price": 1_300_000, "attributes": {"capacity_liter": 6.0}}
    )
    fp.pin(AF500_ID)
    watermark = [T0 + timedelta(seconds=1)]

    task = _task("t_item4_ok")
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=FakeLlm(),
            now=clock,
            audio_mode="on",
            audio_watermark=lambda _s: watermark[0],
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    c1 = s0["card"]
    assert c1 is not None

    # Confirm at t=4s while audio lags
    clock.advance(4)
    await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": c1.card_id}, received_at=clock())},
        cfg,
    )

    # Inject transient timeout on first place_order so order is created on platform but agent must reconcile via operationId
    fp.order_side_effects.append("CREATE_THEN_NETWORK_ERROR")
    clock.advance(3)  # t=7s < expires_at (300s)
    watermark[0] = clock()
    s2 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "BACKLOG_RECHECK"}, received_at=clock())},
        cfg,
    )
    assert s2["gated_confirm"] is None
    assert s2["pending_order"] is not None
    assert len(fp.orders_by_op) == 1

    # Duplicate BACKLOG_RECHECK must NOT create a 2nd order
    s_dup = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "BACKLOG_RECHECK"}, received_at=clock())},
        cfg,
    )
    assert len(fp.orders_by_op) == 1

    # ORDER_RETRY reconciles the in-flight order by operationId -> ORDERED with still exactly 1 order
    clock.advance(5)
    s3 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "ORDER_RETRY"}, received_at=clock())},
        cfg,
    )
    assert len(fp.orders_by_op) == 1
    assert s3["order"] is not None
    assert str(s3["status"]) == "ORDERED"


# ---------------------------------------------------------------------------
# P2 #5: Preserve absolute wait_s deadline across PLAN_UNCHANGED events
# ---------------------------------------------------------------------------


async def test_item5_plan_unchanged_preserves_wait_deadline_and_fires_once_at_t30():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "wait", "wait_s": 30, "reason": "wait 30s before asking"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask now"},
        ],
        ASK_SELLER_PROMPT_ID: {"question": "Shop ơi Nồi AF-500 dung tích bao nhiêu lít ạ?"},
    })
    task = _task("t_item5_wait")
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    # t=0: Planner returns wait_s=30 -> schedules T0 + 30s
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    expected_deadline = (T0 + timedelta(seconds=30)).isoformat()
    assert s0["next_dialogue_at"] == expected_deadline
    planner_calls_0 = len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID])
    assert planner_calls_0 == 1

    # t=1s: Harmless price change event (does not change ActionSpace!) -> PLAN_UNCHANGED, planner NOT called, deadline preserved!
    clock.advance(1)
    ev = fp.update_item(AF500_ID, price=1_290_000)
    s1 = await graph.ainvoke({"item": InboxItem(kind="event", payload=ev, received_at=clock())}, cfg)
    assert s1["decision"].reason_code == "PLAN_UNCHANGED"
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == 1
    assert s1["next_dialogue_at"] == expected_deadline

    # t=30s: DIALOGUE_RETRY fires once -> planner called once -> asks seller
    clock.advance(29)
    s2 = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "DIALOGUE_RETRY"}, received_at=clock())},
        cfg,
    )
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == 2
    assert len(s2["questions"]) == 1
    assert len(fp.comments) == 1


# ---------------------------------------------------------------------------
# P2 #7: Ignore stale QUESTION_TIMEOUT timer after wait_request extension
# ---------------------------------------------------------------------------


async def test_item7_stale_question_timeout_ignored_until_extended_deadline():
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_300_000})
    fp.pin(AF500_ID)

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: [
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "ask", "reason": "ask"},
            {"type": "ask_seller", "live_product_id": AF500_ID, "attributes": ["capacity_liter"], "intent": "reask_with_name", "reason": "reask"},
        ],
        ASK_SELLER_PROMPT_ID: [
            {"question": "Shop ơi Nồi AF-500 dung tích bao nhiêu lít ạ?"},
            {"question": "Shop ơi cho mình hỏi lại riêng Nồi AF-500 dung tích bao nhiêu lít ạ?"},
        ],
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [
                    {
                        "kind": "wait_request",
                        "live_product_id": AF500_ID,
                        "quote": "đợi chị xem lại nha",
                        "speech_ids": ["s_wait"],
                    }
                ],
                "next_action": None,
            }
        ],
    })
    task = _task("t_item7_ext")
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)

    # t=0: Ask question -> original deadline T0 + 60s
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    q = s0["questions"][0]
    assert q.deadline(60) == T0 + timedelta(seconds=60)

    # t=20s: Seller asks to wait -> deadline extended to T0 + 90s
    clock.advance(20)
    sp = SellerSpeech(speech_id="s_wait", text="đợi chị xem lại nha", started_at=clock(), ended_at=clock.advance(1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)
    q_ext = s1["questions"][0]
    assert q_ext.extended is True
    assert q_ext.deadline(60) == T0 + timedelta(seconds=90)
    planner_before = len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID])

    # t=61s: Stale original QUESTION_TIMEOUT arrives -> MUST keep status="waiting" and NOT invoke planner!
    clock.advance(40)  # now = T0 + 61s
    s_stale = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "QUESTION_TIMEOUT", "question_id": q.question_id}, received_at=clock())},
        cfg,
    )
    assert s_stale["questions"][0].status == "waiting"
    assert str(s_stale["status"]) == "WAITING_REPLY"
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == planner_before

    # t=90s: Extended deadline reached -> question times out ONCE and planner runs once
    clock.advance(29)  # now = T0 + 90s
    s_due = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "QUESTION_TIMEOUT", "question_id": q.question_id}, received_at=clock())},
        cfg,
    )
    assert s_due["questions"][0].status == "timeout"
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == planner_before + 1

    # t=91s: Duplicate timeout timer -> no-op, planner NOT called again
    clock.advance(1)
    s_dup = await graph.ainvoke(
        {"item": InboxItem(kind="timer", payload={"type": "QUESTION_TIMEOUT", "question_id": q.question_id}, received_at=clock())},
        cfg,
    )
    assert len([c for c in llm.calls if c["prompt_id"] == PLAN_DIALOGUE_PROMPT_ID]) == planner_before + 1


# ---------------------------------------------------------------------------
# P2 #6: Charge and gate EVERY actual LLM request (including retries)
# ---------------------------------------------------------------------------


class _ScriptedChatModel:
    """Fake BaseChatModel compatible with LlmGateway.with_structured_output that counts every real ainvoke request."""

    def __init__(self, responses: list[Any]):
        self._responses = list(responses)
        self.invocations: list[tuple[type, list[Any]]] = []

    def with_structured_output(self, schema: type, **_kwargs: Any):
        parent = self

        class _Runnable:
            async def ainvoke(self, messages: list[Any]):
                parent.invocations.append((schema, messages))
                if not parent._responses:
                    raise TimeoutError("scripted timeout")
                nxt = parent._responses.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                if isinstance(nxt, dict):
                    return schema.model_validate(nxt)
                return nxt

        return _Runnable()


async def test_item6_understanding_retry_capped_at_task_limit_and_counts_two_when_allowed():
    from livedeal.llm import LlmGateway

    # Case A: Only 1 call left in max_llm_calls -> first attempt fails -> MUST NOT send 2nd retry request!
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    model_one = _ScriptedChatModel([
        {"type": "wait", "wait_s": 0, "reason": "listen"},  # snapshot planner
        TimeoutError("fail-1"),
        {"acts": [], "next_action": None},
    ])
    gw_llm_one = LlmGateway(model_one, timeout_s=5.0)
    task = _task("t_item6_u1").model_copy(
        update={"limits": _task().limits.model_copy(update={"max_llm_calls": 5})}
    )
    graph = build_graph(
        GraphDeps(client=fp, llm=gw_llm_one, now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    model_one.invocations.clear()
    await graph.aupdate_state(cfg, {"llm_calls": 4, "llm_budget": {"tokens": 20.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10, "spent": {"P0": 0, "P1": 0}}}, as_node="act")

    clock.advance(10)
    sp = SellerSpeech(speech_id="s_u1", text="con này 6 lít nha", started_at=clock(), ended_at=clock.advance(1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp, received_at=clock())}, cfg)
    assert len(model_one.invocations) == 1
    assert s1["llm_calls"] == 5

    # Case B: Plenty of budget/cap -> first attempt fails, retry succeeds -> 2 real requests & counters increase by 2!
    clock2 = _Clock(T0)
    fp2 = FakePlatform(now=clock2)
    fp2.pin(AF500_ID)
    model_two = _ScriptedChatModel([
        {"type": "wait", "wait_s": 0, "reason": "listen"},  # snapshot planner
        TimeoutError("fail-1"),  # understand attempt 1 fails
        {  # understand attempt 2 (retry) succeeds!
            "acts": [{"kind": "assert", "live_product_id": AF500_ID, "attribute": "capacity_liter", "value": 6, "unit": "lít", "quote": "6 lít", "speech_ids": ["s_u2"]}],
            "next_action": None,
        },
    ])
    gw_llm_two = LlmGateway(model_two, timeout_s=5.0)
    task2 = _task("t_item6_u2")
    graph2 = build_graph(
        GraphDeps(client=fp2, llm=gw_llm_two, now=clock2, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg2 = {"configurable": {"thread_id": task2.task_id}}
    snap2 = await fp2.get_snapshot(LIVE_ID)
    s_init = await graph2.ainvoke({**initial_state(task2), "item": InboxItem(kind="snapshot", payload=snap2, received_at=clock2())}, cfg2)
    calls_before = s_init["llm_calls"]
    tokens_before = s_init["llm_budget"]["tokens"]
    spent_p1_before = s_init["llm_budget"]["spent"]["P1"]
    model_two.invocations.clear()

    clock2.advance(10)
    sp2 = SellerSpeech(speech_id="s_u2", text="con này 6 lít nha", started_at=clock2(), ended_at=clock2.advance(1), epoch="ep1", seq=1)
    s2 = await graph2.ainvoke({"item": InboxItem(kind="speech", payload=sp2, received_at=clock2())}, cfg2)
    assert len(model_two.invocations) == 2
    assert s2["llm_calls"] == calls_before + 2
    assert s2["llm_budget"]["spent"]["P1"] == spent_p1_before + 2
    assert s2["llm_budget"]["tokens"] == round(tokens_before + (1.0 / 60.0) * 4.0 - 2.0, 6)
    assert any(f.attribute == "capacity_liter" and f.value == 6.0 for f in s2["facts"])


async def test_item6_p1_never_spends_p0_reserve_on_retry_and_fallback_spends_zero():
    from livedeal.gateway import ToolGateway
    from livedeal.llm import LlmGateway

    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    item = fp.items[AF500_ID]
    task = _task("t_item6_p1")

    # 1. Composer P1 with 11 tokens (reserve_p0=10): 1st request fails -> tokens hits 10 -> retry MUST NOT run!
    model_comp = _ScriptedChatModel([TimeoutError("fail-1"), {"question": "Shop ơi Nồi AF-500 mấy lít ạ?"}])
    gw = ToolGateway(fp, llm=LlmGateway(model_comp, timeout_s=5.0), now=clock)
    st = initial_state(task)
    st["world"] = _world()
    st["llm_budget"] = {"tokens": 11.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10, "spent": {"P0": 0, "P1": 0}}
    res, patch = await gw.ask_seller(st, item, "capacity_liter", budget_cls="P1")
    assert res.status == "SUCCESS"
    assert len(model_comp.invocations) == 1
    assert patch["llm_calls"] == 1
    assert patch["llm_budget"]["tokens"] == 10.0  # P0 reserve untouched!

    # 2. Composer P1 with 10 tokens (at reserve_p0) -> fallback without model call -> 0 requests, 0 spent!
    model_zero = _ScriptedChatModel([{"question": "should not be called"}])
    gw2 = ToolGateway(fp, llm=LlmGateway(model_zero, timeout_s=5.0), now=clock)
    st2 = initial_state(task)
    st2["world"] = _world()
    st2["llm_calls"] = 3
    st2["llm_budget"] = {"tokens": 10.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10, "spent": {"P0": 0, "P1": 2}}
    res2, patch2 = await gw2.ask_seller(st2, item, "capacity_liter", budget_cls="P1")
    assert res2.status == "SUCCESS"
    assert len(model_zero.invocations) == 0
    assert patch2["llm_calls"] == 3
    assert patch2.get("llm_budget", st2["llm_budget"])["tokens"] == 10.0

    # 3. Planner P1 with 11 tokens (reserve_p0=10): 1st attempt fails -> retry blocked (1 request), tokens=10, falls back to legacy
    model_plan = _ScriptedChatModel([TimeoutError("plan-fail-1"), {"type": "wait", "wait_s": 0, "reason": "retry"}])
    gw_plan_llm = LlmGateway(model_plan, timeout_s=5.0)
    graph = build_graph(
        GraphDeps(client=fp, llm=gw_plan_llm, now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": "t_item6_plan_p0res"}}
    snap = await fp.get_snapshot(LIVE_ID)
    init = {
        **initial_state(_task("t_item6_plan_p0res")),
        "llm_budget": {"tokens": 11.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10, "spent": {"P0": 0, "P1": 0}},
        "item": InboxItem(kind="snapshot", payload=snap, received_at=clock()),
    }
    s_plan = await graph.ainvoke(init, cfg)
    assert len(model_plan.invocations) == 1
    assert s_plan["llm_calls"] == 1
    assert s_plan["llm_budget"]["tokens"] == 10.0  # P0 reserve untouched; composer fallback also spent 0!


async def test_item6_turn_cap_blocks_retry_when_one_slot_remains_in_turn():
    from livedeal.gateway import MAX_LLM_CALLS_PER_TURN, ToolGateway
    from livedeal.llm import LlmGateway

    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.pin(AF500_ID)
    item = fp.items[AF500_ID]
    task = _task("t_item6_turn")

    model = _ScriptedChatModel([TimeoutError("fail-1"), {"question": "Shop ơi Nồi AF-500 mấy lít ạ?"}])
    gw = ToolGateway(fp, llm=LlmGateway(model, timeout_s=5.0), now=clock)
    st = initial_state(task)
    st["world"] = _world()
    st["turn_llm_calls"] = MAX_LLM_CALLS_PER_TURN - 1  # only 1 call left in this turn!
    st["llm_budget"] = {"tokens": 25.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10, "spent": {"P0": 0, "P1": 0}}
    res, patch = await gw.ask_seller(st, item, "capacity_liter", budget_cls="P1")
    assert res.status == "SUCCESS"
    assert len(model.invocations) == 1
    assert patch["turn_llm_calls"] == MAX_LLM_CALLS_PER_TURN
    assert patch["llm_calls"] == 1


# ---------------------------------------------------------------------------
# P2 #8: Enforce <= 4000 char cap on actual LLM user prompt, no duplicate current turn,
#        keep speech_id, match DIALOGUE_CONTEXT trace, and exclude private buyer fields
# ---------------------------------------------------------------------------


async def test_item8_long_history_and_huge_transcript_stay_within_4000_chars_once_and_match_trace():
    from livedeal.context import build_dialogue_context
    from livedeal.models import Voucher
    from livedeal.perception import understand_seller_turn
    from livedeal.policy import guard

    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_312_000})
    # Add extra cart items with long names to inflate context
    for i in range(8):
        lp_id = f"lp_extra_{i}"
        fp.items[lp_id] = CartItem(
            live_product_id=lp_id,
            product_id=f"p_ex_{i}",
            name=f"Sản phẩm phụ rất dài số {i} " + ("MÔ_TẢ_" * 20),
            category="khac",
            attributes={},
            price=450_000 + i * 1000,
            original_price=500_000,
            stock=3,
            is_pinned=False,
            version=1,
        )
    fp.vouchers["SECRET_VOUCHER"] = Voucher(
        voucher_id="v_sec",
        code="SECRET_VOUCHER",
        type="FixedAmount",
        value=150_000,
        max_value=None,
        min_order_amount=500_000,
        starts_at=T0 - timedelta(minutes=5),
        ends_at=T0 + timedelta(hours=1),
        remaining=10,
        livestream_id=LIVE_ID,
    )
    fp.pin(AF500_ID)

    raw_query = "mua gấp nồi chiên AF500 bí mật dưới 1,5 triệu"
    task = _task("t_item8_ctx", max_total=1_500_000).model_copy(
        update={"product": _task().product.model_copy(update={"query": raw_query})}
    )

    trace_rows: list[dict[str, Any]] = []

    class _TraceSpy:
        async def log(self, task_id, node, reason_code, evidence, data, latency_ms):
            trace_rows.append({"node": node, "reason_code": reason_code, "data": dict(data)})

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 0, "reason": "listen"},
        UNDERSTAND_PROMPT_ID: {"acts": [], "next_action": None},
    })
    graph = build_graph(
        GraphDeps(client=fp, llm=llm, trace=_TraceSpy(), now=clock, dialogue_mode="adaptive"),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    # Seed 6 long prior speech turns in speech_log
    long_history = [
        {
            "speech_id": f"s_old_{idx}",
            "epoch": "ep1",
            "seq": idx,
            "text": f"Lượt cũ số {idx} nói rất dài về sản phẩm " + ("abc def ghi " * 45),
            "started_at": (clock() + timedelta(seconds=idx * 2)).isoformat(),
            "ended_at": (clock() + timedelta(seconds=idx * 2 + 1)).isoformat(),
            "pinned_live_product_id": AF500_ID,
            "gap": False,
        }
        for idx in range(1, 7)
    ]
    await graph.aupdate_state(cfg, {"speech_log": long_history}, as_node="act")
    llm.calls.clear()
    trace_rows.clear()

    # Case 1: Long history + normal current turn -> <= 4000 chars, current appears ONCE, trace matches LLM input
    clock.advance(20)
    sp_cur = SellerSpeech(
        speech_id="s_cur_unique",
        text="Con AF-500 dung tích 6 lít chuẩn nha em UNIQUE_CUR_MARKER",
        started_at=clock(),
        ended_at=clock.advance(1),
        epoch="ep1",
        seq=7,
    )
    await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp_cur, received_at=clock())}, cfg)
    u_calls = [c for c in llm.calls if c["prompt_id"] == UNDERSTAND_PROMPT_ID]
    assert len(u_calls) == 1
    sent_1 = u_calls[0]["user"]
    ctx_traces_1 = [r for r in trace_rows if r["reason_code"] == "DIALOGUE_CONTEXT" and r["data"].get("stage") == "understand"]
    assert len(ctx_traces_1) == 1
    assert len(sent_1) <= 4000
    assert sent_1 == ctx_traces_1[0]["data"]["context"]
    assert sent_1.count("id=s_cur_unique") == 1
    assert sent_1.count("UNIQUE_CUR_MARKER") == 1
    for forbidden in ("1500000", "1.500.000", "1312000", "SECRET_VOUCHER", raw_query, ">=", "≥"):
        assert forbidden not in sent_1

    # Case 2: One VERY LONG current transcript (5500 chars) -> <= 4000 chars, id preserved once, trace matches LLM input
    llm.calls.clear()
    trace_rows.clear()
    clock.advance(10)
    huge_text = "Con AF-500 6 lít " + ("siêu ngon siêu bền " * 300)
    assert len(huge_text) > 5000
    sp_huge = SellerSpeech(
        speech_id="s_huge_turn",
        text=huge_text,
        started_at=clock(),
        ended_at=clock.advance(2),
        epoch="ep1",
        seq=8,
    )
    await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp_huge, received_at=clock())}, cfg)
    u_calls_2 = [c for c in llm.calls if c["prompt_id"] == UNDERSTAND_PROMPT_ID]
    assert len(u_calls_2) == 1
    sent_2 = u_calls_2[0]["user"]
    ctx_traces_2 = [r for r in trace_rows if r["reason_code"] == "DIALOGUE_CONTEXT" and r["data"].get("stage") == "understand"]
    assert len(ctx_traces_2) == 1
    assert len(sent_2) <= 4000
    assert sent_2 == ctx_traces_2[0]["data"]["context"]
    assert sent_2.count("id=s_huge_turn") == 1
    for forbidden in ("1500000", "1.500.000", "1312000", "SECRET_VOUCHER", raw_query, ">=", "≥"):
        assert forbidden not in sent_2

    # Case 3: Direct understand_seller_turn call when ctx was built without current_speech also enforces cap & no dup
    st_snap = (await graph.aget_state(cfg)).values
    sp_direct = SellerSpeech(
        speech_id="s_direct_huge",
        text="Nồi 6 lít " + ("nói rất dài " * 400),
        started_at=clock(),
        ended_at=clock.advance(1),
        epoch="ep1",
        seq=9,
    )
    st_with_cur = {
        **st_snap,
        "speech_log": [
            *list(st_snap.get("speech_log") or []),
            {
                "speech_id": sp_direct.speech_id,
                "epoch": sp_direct.epoch,
                "seq": sp_direct.seq,
                "text": sp_direct.text,
                "started_at": sp_direct.started_at.isoformat(),
                "ended_at": sp_direct.ended_at.isoformat(),
                "pinned_live_product_id": AF500_ID,
                "gap": False,
            },
        ],
    }
    cur_g = guard(st_with_cur, now=clock())
    ctx_plain = build_dialogue_context(st_with_cur, space=cur_g if not hasattr(cur_g, "action") else None, now=clock())
    llm_direct = FakeLlm({UNDERSTAND_PROMPT_ID: {"acts": [], "next_action": None}})
    await understand_seller_turn(llm_direct, ctx_plain, sp_direct)
    sent_3 = llm_direct.calls[0]["user"]
    assert len(sent_3) <= 4000
    assert sent_3.count("id=s_direct_huge") == 1


# ---------------------------------------------------------------------------
# A1.3 + Step 4: Broad retraction without numbers/item name & variant attribution
# ---------------------------------------------------------------------------


async def test_broad_retraction_without_numbers_or_item_name_invalidates_card_and_blocks_order():
    """When a speech-backed ConfirmCard is active, a seller retraction with NO numbers and NO item name
    (e.g. 'em xin rút lại thông tin vừa nói') must be examined at P0, invalidate the spoken fact & card,
    and prevent any order when buyer presses Confirm."""
    from livedeal.models import Fact
    from livedeal.perception import should_understand

    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_312_000, "attributes": {}})
    fp.pin(AF500_ID)
    task = _task("t_broad_retract")

    world = WorldModel(live=fp.live, cart=dict(fp.items), pinned=AF500_ID, live_status="live")
    sp_retract = SellerSpeech(
        speech_id="s_ret",
        text="em xin rút lại thông tin vừa nói",
        started_at=T0 + timedelta(seconds=30),
        ended_at=T0 + timedelta(seconds=32),
        epoch="ep1",
        seq=2,
    )
    sp_unexpected = SellerSpeech(
        speech_id="s_unexp",
        text="khoan mọi người ơi đợi em mở hộp chút nha",
        started_at=T0 + timedelta(seconds=30),
        ended_at=T0 + timedelta(seconds=32),
        epoch="ep1",
        seq=2,
    )
    assert (
        should_understand(
            sp_retract,
            world=world,
            questions=[],
            facts=[],
            speech_log=[],
            has_card_or_candidate=True,
            now=sp_retract.ended_at,
            reply_timeout_s=60,
        )
        == "P0"
    )
    assert (
        should_understand(
            sp_unexpected,
            world=world,
            questions=[],
            facts=[],
            speech_log=[],
            has_card_or_candidate=True,
            now=sp_unexpected.ended_at,
            reply_timeout_s=60,
            has_speech_backed_card=True,
        )
        == "P0"
    )

    # Unit check on verify_understanding with attribute=None, live_product_id=None
    spoken_fact = Fact(
        live_product_id=AF500_ID,
        attribute="capacity_liter",
        value=5.5,
        source="seller_speech",
        evidence_event_id="s1",
        evidence_text="5,5 lít",
        observed_at=T0 + timedelta(seconds=5),
        status="verified",
    )
    v = verify_understanding(
        SpeechUnderstanding(
            acts=[
                SpeechAct(
                    kind="negate",
                    live_product_id=None,
                    attribute=None,
                    quote="em xin rút lại thông tin vừa nói",
                    speech_ids=["s_ret"],
                )
            ]
        ),
        current=sp_retract,
        world=world,
        speech_log=[],
        questions=[],
        facts=[spoken_fact],
        observations=[],
        now=sp_retract.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert v.facts == []
    assert v.rejected == []
    assert v.invalidate == [(AF500_ID, "capacity_liter")]

    # Full adaptive graph flow: speech -> ConfirmCard -> retraction -> card invalidated -> USER_CONFIRMED -> 0 orders
    trace_rows: list[dict[str, Any]] = []

    class _Trace:
        async def log(self, task_id, node, reason_code, evidence, data, latency_ms):
            trace_rows.append({"node": node, "reason_code": reason_code, "evidence": evidence, "data": data})

    llm = FakeLlm({
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [
                    {
                        "kind": "assert",
                        "live_product_id": AF500_ID,
                        "attribute": "capacity_liter",
                        "value": 5.5,
                        "unit": "lít",
                        "quote": "5,5 lít",
                        "speech_ids": ["s1"],
                    }
                ],
                "next_action": None,
            },
            {
                "acts": [
                    {
                        "kind": "negate",
                        "live_product_id": None,
                        "attribute": None,
                        "quote": "em xin rút lại thông tin vừa nói",
                        "speech_ids": ["s2"],
                    }
                ],
                "next_action": None,
            },
        ],
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 10},
    })
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=llm,
            trace=_Trace(),
            now=clock,
            speech_needs_confirm=False,
            dialogue_mode="adaptive",
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    clock.advance(5)
    sp1 = SellerSpeech(speech_id="s1", text="Con AF-500 này 5,5 lít nha em", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp1, received_at=clock())}, cfg)
    assert s1["card"] is not None
    card_id = s1["card"].card_id

    # 15s later, seller retracts with NO numbers and NO item name
    clock.advance(15)
    sp2 = SellerSpeech(speech_id="s2", text="em xin rút lại thông tin vừa nói", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=2)
    s2 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp2, received_at=clock())}, cfg)
    assert s2["card"] is None
    assert "CARD_INVALIDATED" in s2["reasons"]
    assert all(f.status == "stale" for f in s2["facts"] if f.source == "seller_speech")

    # Context sent to LLM on retraction must include active card product WITHOUT leaking price/budget
    ctx_traces = [r for r in trace_rows if r["reason_code"] == "DIALOGUE_CONTEXT" and r["evidence"] == ["s2"]]
    assert len(ctx_traces) == 1
    ctx_text = ctx_traces[0]["data"]["context"]
    assert AF500_ID in ctx_text
    assert "1312000" not in ctx_text and "1500000" not in ctx_text
    eval_inv = [r for r in trace_rows if r["reason_code"] == "EVALUATED" and r["data"].get("card_invalidated")]
    assert len(eval_inv) == 1
    assert eval_inv[0]["data"]["invalidated_reason"] == "CONSTRAINT_NO_LONGER_MET"

    # Buyer clicks Confirm right after -> refused, 0 orders placed!
    clock.advance(1)
    s3 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())},
        cfg,
    )
    assert s3["order"] is None
    assert fp.orders_by_op == {}
    assert "CARD_NOT_FOUND" in s3["reasons"]


def test_same_product_variant_attribution_with_model_code_and_color():
    """Two variants sharing the same product_id & model code (AF-500 Đen vs AF-500 Xanh)
    must each attribute cleanly when the seller states different capacities per color."""
    fp = FakePlatform(now=lambda: T0)
    lp_den = "a1000000-0000-4000-8000-000000000011"
    lp_xanh = "a1000000-0000-4000-8000-000000000012"
    base = fp.items[AF500_ID]
    item_den = base.model_copy(
        update={
            "live_product_id": lp_den,
            "product_id": "prod_af500_shared",
            "variant_id": "var_den",
            "name": "Nồi chiên không dầu AF-500 - Đen",
            "attributes": {"color": "đen"},
        }
    )
    item_xanh = base.model_copy(
        update={
            "live_product_id": lp_xanh,
            "product_id": "prod_af500_shared",
            "variant_id": "var_xanh",
            "name": "Nồi chiên không dầu AF-500 - Xanh",
            "attributes": {"color": "xanh"},
        }
    )
    world = WorldModel(
        live=fp.live,
        cart={lp_den: item_den, lp_xanh: item_xanh},
        pinned=lp_den,
        live_status="live",
    )
    sp = SellerSpeech(
        speech_id="s_var",
        text="Nồi AF-500 màu đen chỉ 4 lít thôi, còn nồi AF-500 màu xanh là 5,5 lít nha",
        started_at=T0 + timedelta(seconds=10),
        ended_at=T0 + timedelta(seconds=14),
        epoch="ep1",
        seq=1,
    )
    u = SpeechUnderstanding(
        acts=[
            SpeechAct(
                kind="assert",
                live_product_id=lp_den,
                attribute="capacity_liter",
                value=4.0,
                unit="lít",
                quote="4 lít",
                speech_ids=["s_var"],
            ),
            SpeechAct(
                kind="other_product",
                live_product_id=lp_xanh,
                attribute="capacity_liter",
                value=5.5,
                unit="lít",
                quote="5,5 lít",
                speech_ids=["s_var"],
            ),
        ]
    )
    v = verify_understanding(
        u,
        current=sp,
        world=world,
        speech_log=[],
        questions=[],
        facts=[],
        observations=[],
        now=sp.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert v.rejected == []
    assert {(f.live_product_id, f.value) for f in v.facts} == {(lp_den, 4.0), (lp_xanh, 5.5)}


def test_task_worker_config_exposes_non_secret_langsmith_metadata():
    from livedeal.runtime import TaskWorker

    fp = FakePlatform(now=lambda: T0)
    task = _task("t_meta")
    graph = build_graph(GraphDeps(client=fp, llm=FakeLlm(), now=lambda: T0, dialogue_mode="adaptive"), checkpointer=MemorySaver(serde=make_serde()))
    worker = TaskWorker(task, graph, fp, dialogue_mode="adaptive")
    cfg = worker.config
    assert cfg["configurable"]["thread_id"] == "t_meta"
    assert cfg["metadata"] == {
        "thread_id": "t_meta",
        "live_id": task.live_id,
        "dialogue_mode": "adaptive",
        "close_mode": task.close_mode,
    }
    assert "mode:adaptive" in cfg["tags"]
    assert f"close:{task.close_mode}" in cfg["tags"]


def test_correction_referencing_already_answered_question_is_not_rejected():
    """Caught by live gpt-5.4-mini verification: when a seller corrects a previously answered question
    and the LLM links answers_question_id to that answered question, verify_understanding must NOT
    drop the correction with QUESTION_NOT_OPEN (it drops the open-question privilege and still requires
    full quote, unit, and item attribution verification)."""
    w = _world(pinned=AF500_ID)
    q_answered = Question(
        question_id="q_ans_1",
        live_product_id=AF500_ID,
        attribute="capacity_liter",
        text="Dung tích bao nhiêu lít?",
        asked_at=T0,
        status="answered",
    )
    sp = SellerSpeech(
        speech_id="s_corr",
        text="À khoan em xin lỗi nhìn nhầm hộp rồi, con AF-500 này thực tế chỉ có 4 lít thôi nha",
        started_at=T0 + timedelta(seconds=20),
        ended_at=T0 + timedelta(seconds=23),
        epoch="ep1",
        seq=2,
    )
    v = verify_understanding(
        SpeechUnderstanding(
            acts=[
                SpeechAct(
                    kind="correction",
                    live_product_id=AF500_ID,
                    attribute="capacity_liter",
                    value=4.0,
                    unit="liter",
                    quote="con AF-500 này thực tế chỉ có 4 lít thôi nha",
                    speech_ids=["s_corr"],
                    answers_question_id="q_ans_1",
                )
            ]
        ),
        current=sp,
        world=w,
        speech_log=[],
        questions=[q_answered],
        facts=[],
        observations=[],
        now=sp.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert v.rejected == []
    assert len(v.facts) == 1 and v.facts[0].value == 4.0

    # Bare number STILL rejected even on correction referencing an answered question (no open-question privilege!)
    sp_bare = SellerSpeech(
        speech_id="s_corr_bare",
        text="À nhầm 4 nha",
        started_at=T0 + timedelta(seconds=25),
        ended_at=T0 + timedelta(seconds=27),
        epoch="ep1",
        seq=3,
    )
    v_bare = verify_understanding(
        SpeechUnderstanding(
            acts=[
                SpeechAct(
                    kind="correction",
                    live_product_id=AF500_ID,
                    attribute="capacity_liter",
                    value=4.0,
                    quote="nhầm 4 nha",
                    speech_ids=["s_corr_bare"],
                    answers_question_id="q_ans_1",
                )
            ]
        ),
        current=sp_bare,
        world=w,
        speech_log=[],
        questions=[q_answered],
        facts=[],
        observations=[],
        now=sp_bare.ended_at,
        reply_timeout_s=60,
        speech_needs_confirm=False,
    )
    assert v_bare.facts == []
    assert (0, BARE_NUMBER) in v_bare.rejected


# ---------------------------------------------------------------------------
# P1.1 (2026-12-02 review): Unread speech while speech-backed ConfirmCard is active
# ---------------------------------------------------------------------------


async def test_p1_1_unread_retraction_when_llm_budget_exhausted_invalidates_card_and_blocks_order():
    """Exact P1.1 repro: adaptive + confirm_first + max_llm_calls=2.
    Turn 0 planner waits (call 1); Turn 1 seller says 5.5L -> card opens (call 2);
    Turn 2 seller says 'Dung tích lúc nãy em báo trật rồi ạ' (not matching regex) with 0 LLM calls left.
    Must invalidate the speech-backed card, keep llm_calls == 2, and place 0 orders on USER_CONFIRMED."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_312_000, "attributes": {}})
    fp.pin(AF500_ID)
    task = _task("t_p1_1_budget").model_copy(
        update={"limits": _task().limits.model_copy(update={"max_llm_calls": 2})}
    )

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 10},
        UNDERSTAND_PROMPT_ID: {
            "acts": [
                {
                    "kind": "assert",
                    "live_product_id": AF500_ID,
                    "attribute": "capacity_liter",
                    "value": 5.5,
                    "unit": "lít",
                    "quote": "5,5 lít",
                    "speech_ids": ["s1"],
                }
            ],
            "next_action": None,
        },
    })
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=llm,
            now=clock,
            speech_needs_confirm=False,
            dialogue_mode="adaptive",
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)
    assert s0["llm_calls"] == 1

    # Turn 1: seller states 5.5L -> ConfirmCard opens and llm_calls hits cap (2)
    clock.advance(5)
    sp1 = SellerSpeech(speech_id="s1", text="Con AF-500 này 5,5 lít nha em", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp1, received_at=clock())}, cfg)
    assert s1["card"] is not None
    assert s1["llm_calls"] == 2
    card_id = s1["card"].card_id

    # Turn 2: seller uses regional retraction wording NOT in regex while LLM budget is exhausted
    clock.advance(10)
    sp2 = SellerSpeech(speech_id="s2", text="Dung tích lúc nãy em báo trật rồi ạ", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=2)
    s2 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp2, received_at=clock())}, cfg)
    assert s2["llm_calls"] == 2
    assert s2["card"] is None
    assert "CARD_INVALIDATED" in s2["reasons"]

    # Turn 3: buyer presses Confirm on the saved card_id -> refused, 0 orders, no replacement card, llm_calls stays 2
    clock.advance(1)
    s3 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())},
        cfg,
    )
    assert s3["llm_calls"] == 2
    assert s3["card"] is None
    assert s3["order"] is None
    assert len(fp.order_requests) == 0


async def test_p1_1_unusable_understanding_with_remaining_budget_invalidates_card_and_blocks_order():
    """P1.1 second case: budget IS still available, but understand_seller_turn returns None (model failure /
    unusable JSON) on a new seller turn while a speech-backed ConfirmCard is active -> must invalidate card,
    prevent re-issuing a card on stale evidence, and place 0 orders on USER_CONFIRMED."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_312_000, "attributes": {}})
    fp.pin(AF500_ID)
    task = _task("t_p1_1_unusable")  # max_llm_calls = 30

    import pytest
    from pydantic import ValidationError

    # Malformed payloads without 'acts' must fail schema validation (causing LlmGateway.json -> None)
    with pytest.raises(ValidationError):
        SpeechUnderstanding.model_validate({"not_valid_schema": True})

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 10},
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [
                    {
                        "kind": "assert",
                        "live_product_id": AF500_ID,
                        "attribute": "capacity_liter",
                        "value": 5.5,
                        "unit": "lít",
                        "quote": "5,5 lít",
                        "speech_ids": ["s1"],
                    }
                ],
                "next_action": None,
            },
            # 2nd understanding call returns None (model timeout / 5xx / unusable JSON)
            None,
        ],
    })
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=llm,
            now=clock,
            speech_needs_confirm=False,
            dialogue_mode="adaptive",
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    clock.advance(5)
    sp1 = SellerSpeech(speech_id="s1", text="Con AF-500 này 5,5 lít nha em", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp1, received_at=clock())}, cfg)
    assert s1["card"] is not None
    card_id = s1["card"].card_id

    # Turn 2: model fails to return usable SpeechUnderstanding even with budget remaining
    clock.advance(10)
    sp2 = SellerSpeech(speech_id="s2", text="Dung tích lúc nãy em báo trật rồi ạ", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=2)
    s2 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp2, received_at=clock())}, cfg)
    assert s2["card"] is None
    assert "CARD_INVALIDATED" in s2["reasons"]

    # Turn 3: confirming old card places 0 orders and does not re-issue a card from stale evidence
    clock.advance(1)
    s3 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())},
        cfg,
    )
    assert s3["card"] is None
    assert s3["order"] is None
    assert len(fp.order_requests) == 0


async def test_p1_1_control_valid_speech_backed_card_still_orders_on_confirm():
    """P1.1 control case: when the model successfully understands subsequent unrelated chatter (not None),
    the valid speech-backed ConfirmCard stays open and USER_CONFIRMED places exactly 1 order."""
    clock = _Clock(T0)
    fp = FakePlatform(now=clock)
    fp.vouchers.clear()
    fp.items[AF500_ID] = fp.items[AF500_ID].model_copy(update={"price": 1_312_000, "attributes": {}})
    fp.pin(AF500_ID)
    task = _task("t_p1_1_control")

    llm = FakeLlm({
        PLAN_DIALOGUE_PROMPT_ID: {"type": "wait", "wait_s": 10},
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [
                    {
                        "kind": "assert",
                        "live_product_id": AF500_ID,
                        "attribute": "capacity_liter",
                        "value": 5.5,
                        "unit": "lít",
                        "quote": "5,5 lít",
                        "speech_ids": ["s1"],
                    }
                ],
                "next_action": None,
            },
            {
                "acts": [
                    {
                        "kind": "unrelated",
                        "quote": "Cảm ơn cả nhà đã thả tim nha",
                        "speech_ids": ["s2"],
                    }
                ],
                "next_action": None,
            },
        ],
    })
    graph = build_graph(
        GraphDeps(
            client=fp,
            llm=llm,
            now=clock,
            speech_needs_confirm=False,
            dialogue_mode="adaptive",
        ),
        checkpointer=MemorySaver(serde=make_serde()),
    )
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(LIVE_ID)
    await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock())}, cfg)

    clock.advance(5)
    sp1 = SellerSpeech(speech_id="s1", text="Con AF-500 này 5,5 lít nha em", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp1, received_at=clock())}, cfg)
    assert s1["card"] is not None
    card_id = s1["card"].card_id

    clock.advance(10)
    sp2 = SellerSpeech(speech_id="s2", text="Cảm ơn cả nhà đã thả tim nha", started_at=clock(), ended_at=clock.advance(2), epoch="ep1", seq=2)
    s2 = await graph.ainvoke({"item": InboxItem(kind="speech", payload=sp2, received_at=clock())}, cfg)
    assert s2["card"] is not None and s2["card"].card_id == card_id

    clock.advance(1)
    s3 = await graph.ainvoke(
        {"item": InboxItem(kind="user", payload={"type": "USER_CONFIRMED", "card_id": card_id}, received_at=clock())},
        cfg,
    )
    assert s3["order"] is not None
    assert len(fp.order_requests) == 1
