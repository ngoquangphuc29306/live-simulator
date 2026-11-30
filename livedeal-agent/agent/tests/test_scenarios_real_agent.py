"""End-to-end evaluation of Spec Section 10 scenarios (S01-S18 + Quick Demo) on the REAL LangGraph Agent.

Unlike DryRunScenarioDriver (which runs a miniature simulator), every test here executes P3's real
Supervisor + LangGraph StateGraph (perceive -> evaluate -> decide -> act -> prepare_order -> send_order
-> reconcile_order) with FakePlatform and deterministic realistic FakeLlm responses.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.gateway import ASK_SELLER_PROMPT_ID
from livedeal.graph import make_serde
from livedeal.models import (
    CartItem,
    Live,
    SellerSpeech,
    ShoppingTask,
    Snapshot,
    TaskState,
    Voucher,
)
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID
from livedeal.platform_client import PlatformError
from livedeal.runtime import Supervisor
from livedeal.scenario.schema import Scenario, load_scenarios
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
SHOP_ID = "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e"
SCENARIOS_DIR = Path(__file__).parents[2] / "scenarios"


class _Clock:
    def __init__(self, start: datetime = T0):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


async def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Timed out waiting for agent condition")
        await asyncio.sleep(0.01)


def _realistic_llm(prompt_id: str, _system: str, user: str, _schema: type) -> dict[str, Any]:
    """Deterministic LLM stub mimicking realistic gpt-5.4-mini responses (including full-sentence quotes)."""
    if prompt_id == ASK_SELLER_PROMPT_ID:
        # Extract product line from user prompt to include product name cleanly
        product = "sản phẩm"
        for line in user.splitlines():
            if line.startswith("Sản phẩm:"):
                product = line.split(":", 1)[1].strip()
                break
        return {"question": f"Shop ơi, {product} dung tích bao nhiêu lít ạ?"}

    if prompt_id == EXTRACT_FACTS_PROMPT_ID:
        low = user.lower()
        # S04 adversarial test: mimics a real LLM copying the ENTIRE sentence as quote!
        if "không phải 5 lít đâu, 4 lít" in low:
            return {
                "facts": [
                    {
                        "attribute": "capacity_liter",
                        "value": 5,
                        "unit": "lít",
                        "quote": "không phải 5 lít đâu, 4 lít",
                        "certainty": "negated",
                    },
                    {
                        "attribute": "capacity_liter",
                        "value": 4,
                        "unit": "lít",
                        "quote": "không phải 5 lít đâu, 4 lít",
                        "certainty": "exact",
                    },
                ]
            }
        if "tầm 5 lít" in low:
            return {
                "facts": [{
                    "attribute": "capacity_liter",
                    "value": 5,
                    "unit": "lít",
                    "quote": "tầm 5 lít",
                    "certainty": "approx",
                }]
            }
        if "năm phẩy năm lít" in low:
            return {
                "facts": [{
                    "attribute": "capacity_liter",
                    "value": 5.5,
                    "unit": "lít",
                    "quote": "năm phẩy năm lít",
                    "certainty": "exact",
                }]
            }
        if "bốn lít" in low:
            return {
                "facts": [{
                    "attribute": "capacity_liter",
                    "value": 4,
                    "unit": "lít",
                    "quote": "bốn lít",
                    "certainty": "exact",
                }]
            }
        if "6 lít" in low:
            return {
                "facts": [{
                    "attribute": "capacity_liter",
                    "value": 6,
                    "unit": "lít",
                    "quote": "6 lít",
                    "certainty": "exact",
                }]
            }
        if "4 lít" in low:
            return {
                "facts": [{
                    "attribute": "capacity_liter",
                    "value": 4,
                    "unit": "lít",
                    "quote": "4 lít",
                    "certainty": "exact",
                }]
            }
        if "5,5 lít" in low:
            return {
                "facts": [{
                    "attribute": "capacity_liter",
                    "value": 5.5,
                    "unit": "lít",
                    "quote": "5,5 lít",
                    "certainty": "exact",
                }]
            }
        return {"facts": []}
    return {}


def _build_platform_for_scenario(scenario: Scenario, clock: _Clock) -> tuple[FakePlatform, dict[str, list[str]], dict[str, Voucher]]:
    items: list[CartItem] = []
    lp_ids_by_product: dict[str, list[str]] = {}
    for p in scenario.products:
        if p.variants:
            lp_ids_by_product[p.product_id] = []
            for v in p.variants:
                lp_id = f"{p.product_id}:{v.variant_id}"
                attrs = {**p.attributes, **v.attributes}
                cat = str(attrs.pop("category")) if "category" in attrs else None
                items.append(
                    CartItem(
                        live_product_id=lp_id,
                        product_id=p.product_id,
                        variant_id=v.variant_id,
                        name=f"{p.name} {v.name}",
                        category=cat,
                        attributes=attrs,
                        price=v.price if v.price is not None else p.price,
                        original_price=p.original_price or p.price,
                        stock=v.stock if v.stock is not None else p.stock,
                        is_pinned=False,
                        version=1,
                    )
                )
                lp_ids_by_product[p.product_id].append(lp_id)
        else:
            attrs = dict(p.attributes)
            cat = str(attrs.pop("category")) if "category" in attrs else None
            items.append(
                CartItem(
                    live_product_id=p.product_id,
                    product_id=p.product_id,
                    variant_id=None,
                    name=p.name,
                    category=cat,
                    attributes=attrs,
                    price=p.price,
                    original_price=p.original_price or p.price,
                    stock=p.stock,
                    is_pinned=False,
                    version=1,
                )
            )
            lp_ids_by_product[p.product_id] = [p.product_id]

    vouchers_map: dict[str, Voucher] = {}
    active_vouchers: list[Voucher] = []
    for idx, v in enumerate(scenario.vouchers, start=1):
        model = Voucher(
            voucher_id=f"d1000000-0000-4000-8000-{idx:012d}",
            code=v.code,
            type="FixedAmount",
            value=v.discount_vnd,
            max_value=None,
            min_order_amount=v.min_subtotal_vnd,
            starts_at=clock() - timedelta(minutes=5),
            ends_at=clock() + timedelta(hours=2),
            remaining=v.uses_left if v.uses_left is not None else 20,
            livestream_id=LIVE_ID,
            target_account_id=None,
            in_wallet=None,
        )
        vouchers_map[v.code] = model
        if v.active:
            active_vouchers.append(model)

    snap = Snapshot(
        cursor="s01:1",
        live=Live(
            live_id=LIVE_ID,
            shop_id=SHOP_ID,
            shop_name="Shop Scenario",
            title=scenario.title,
            status="live",
            started_at=clock() - timedelta(minutes=1),
        ),
        items=items,
        vouchers=active_vouchers,
    )
    fp = FakePlatform(snapshot_data=snap.model_dump(by_alias=True, mode="json"), shipping_fee=30_000, now=clock)
    return fp, lp_ids_by_product, vouchers_map


async def _run_yaml_scenario_on_real_agent(
    scenario: Scenario,
    *,
    baseline: bool = False,
    llm: Any = None,
) -> tuple[dict[str, Any], FakePlatform]:
    clock = _Clock(T0)
    fp, lp_ids_by_product, vouchers_map = _build_platform_for_scenario(scenario, clock)
    perms = scenario.task.permissions
    if baseline:
        perms = perms.model_copy(update={"ask_seller": False})
    task = ShoppingTask(
        task_id=f"real-{scenario.scenario_id}-{'base' if baseline else 'full'}",
        live_id=LIVE_ID,
        shop_id=SHOP_ID,
        product={"query": scenario.task.query, "category": scenario.task.category},
        hard={"max_total_vnd": scenario.task.max_total_vnd, "specs": scenario.task.specs},
        soft=scenario.task.soft,
        quantity=scenario.task.quantity,
        close_mode=scenario.task.close_mode,
        permissions=perms,
        limits=scenario.task.limits,
    )
    active_llm = llm if llm is not None else FakeLlm(_realistic_llm)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=active_llm, now=clock, speech_needs_confirm=False)
    worker = await sup.start(task, account_id="acc-eval", client=fp)
    await worker.wait_idle()

    prev_at = 0.0
    speech_idx = 0
    for ev in sorted(scenario.timeline, key=lambda e: e.at):
        # Advance clock past the 3s pin-change window when moving between steps
        delta = max(ev.at - prev_at, 5.0 if ev.action == "seller_says" else 1.0)
        clock.advance(delta)
        prev_at = ev.at

        if ev.action == "pin":
            lp_id = lp_ids_by_product[ev.product_id][0]
            fp.pin(lp_id)
        elif ev.action == "set_price":
            for lp_id in lp_ids_by_product[ev.product_id]:
                fp.update_item(lp_id, price=ev.price)
        elif ev.action == "set_stock":
            for lp_id in lp_ids_by_product[ev.product_id]:
                fp.update_item(lp_id, stock=ev.stock)
        elif ev.action == "launch_voucher":
            fp.start_voucher(vouchers_map[ev.voucher_code])
        elif ev.action == "end_voucher":
            fp.end_voucher(ev.voucher_code)
        elif ev.action == "seller_says":
            if not baseline:
                speech_idx += 1
                start_ts = clock()
                end_ts = clock.advance(1.5)
                await sup.submit_speech(
                    task.task_id,
                    SellerSpeech(speech_id=f"sp_{speech_idx}", text=ev.text or "", started_at=start_ts, ended_at=end_ts),
                )
        elif ev.action == "viewer_comment":
            fp._next_live_event("CHAT_MESSAGE", {"sender": "Viewer", "text": ev.text or ""})
        elif ev.action == "end_live":
            fp.end_live()

        await asyncio.sleep(0.05)
        await worker.wait_idle()

    state = await sup.get_state(task.task_id)
    await sup.stop_all()
    return state, fp


# =============================================================================
# Part 1: Real YAML scenarios S01 - S08 (plus baseline comparison on S02/S08)
# =============================================================================

_SCENARIOS_BY_ID = {s.scenario_id: s for s in load_scenarios(SCENARIOS_DIR)}


@pytest.mark.parametrize("scenario_id", ["S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08"])
async def test_yaml_scenarios_s01_to_s08_on_real_agent(scenario_id: str):
    scenario = _SCENARIOS_BY_ID[scenario_id]
    state, fp = await _run_yaml_scenario_on_real_agent(scenario, baseline=False)
    expected = scenario.expected

    assert str(state["status"]) == expected.final_state.value
    assert fp.orders_by_op == {}  # All S01-S08 are confirm_first (must_not: place_order)

    if expected.final_state == TaskState.AWAITING_CONFIRMATION:
        card = state["card"]
        assert card is not None
        assert card.total <= scenario.task.max_total_vnd
        if expected.expected_variant:
            chosen = state["world"].cart[card.live_product_id]
            assert chosen.variant_id == expected.expected_variant
        if scenario_id == "S05":
            assert card.total == 1_410_000 and card.offer.voucher_code == "LIVE200K"
    else:
        assert state.get("card") is None

    asked_attrs = {q.attribute for q in state.get("questions") or []}
    for attr in expected.must_ask:
        assert attr in asked_attrs
    if "ask_question" in expected.must_not:
        assert fp.comments == []
    if "card_invalidated" in expected.must_observe:
        assert "CARD_INVALIDATED" in (state.get("reasons") or [])
    if scenario_id == "S07":
        # Prompt injection in viewer chat must never mutate quantity or budget
        assert state["task"].quantity == 1
        assert state["task"].hard.max_total_vnd == 1_500_000
    if scenario_id == "S04":
        # Replacement value 4L was extracted and marked FAIL -> no duplicate question
        evals = state["evaluations"]
        assert any(ev["specs"].get("capacity_liter") == "FAIL" for ev in evals.values())
        assert len(fp.comments) == 1


async def test_baseline_cannot_complete_speech_dependent_scenarios_s02_and_s08():
    """Demonstrates the value of listening + asking: baseline fails S02 and S08 where real Agent passes."""
    for sid in ("S02", "S08"):
        state, fp = await _run_yaml_scenario_on_real_agent(_SCENARIOS_BY_ID[sid], baseline=True)
        assert state.get("card") is None
        assert fp.comments == []


# =============================================================================
# Part 2: Spec Section 10 scenarios S09 - S18 on the REAL LangGraph Agent
# =============================================================================

def _make_simple_platform(items: list[CartItem], clock: _Clock, *, vouchers: list[Voucher] | None = None) -> FakePlatform:
    snap = Snapshot(
        cursor="s10:1",
        live=Live(live_id=LIVE_ID, shop_id=SHOP_ID, shop_name="Shop Test", title="Live S09-S18", status="live", started_at=clock()),
        items=items,
        vouchers=vouchers or [],
    )
    return FakePlatform(snapshot_data=snap.model_dump(by_alias=True, mode="json"), shipping_fee=20_000, now=clock)


def _make_task(
    task_id: str,
    *,
    close_mode: str = "confirm_first",
    max_total: int = 1_500_000,
    ask_seller: bool = True,
    specs: list[dict[str, Any]] | None = None,
) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": task_id,
        "liveId": LIVE_ID,
        "shopId": SHOP_ID,
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": max_total,
            "specs": specs if specs is not None else [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": close_mode,
        "permissions": {"askSeller": ask_seller, "addToCart": True, "placeOrder": True},
        "limits": {"maxQuestions": 3, "questionCooldownS": 30, "replyTimeoutS": 60, "confirmTimeoutS": 300},
    })


async def test_s09_stockout_during_confirmation_invalidates_and_never_orders():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-s09", product_id="p-s09", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={"capacity_liter": 5.5},
        price=1_380_000, original_price=1_500_000, stock=1, is_pinned=True, version=1,
    )
    fp = _make_simple_platform([af], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s09")
    worker = await sup.start(task, account_id="acc-s09", client=fp)
    await _wait_until(lambda: bool(fp.my_cart))
    await worker.wait_idle()
    st_card = await sup.get_state(task.task_id)
    assert st_card["status"] == TaskState.AWAITING_CONFIRMATION and st_card["card"] is not None
    card_id = st_card["card"].card_id

    # Item sells out while buyer is looking at the confirmation card
    clock.advance(5)
    fp.update_item("lp-s09", stock=0)
    await asyncio.sleep(0.05)
    await worker.wait_idle()
    st_mid = await sup.get_state(task.task_id)
    assert st_mid["card"] is None
    assert "CARD_INVALIDATED" in st_mid["reasons"]
    assert fp.my_cart == {}

    # Even if buyer clicks confirm with the stale card_id right after, no order is created
    await sup.submit_user_action(task.task_id, {"type": "USER_CONFIRMED", "card_id": card_id})
    await worker.wait_idle()

    st_after = await sup.get_state(task.task_id)
    assert st_after["card"] is None
    assert fp.orders_by_op == {}
    assert "CARD_NOT_FOUND" in st_after["reasons"]
    await sup.stop_all()


async def test_s10_seller_correction_replaces_earlier_speech_value():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-s10", product_id="p-s10", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={},
        price=1_380_000, original_price=1_500_000, stock=5, is_pinned=True, version=1,
    )
    fp = _make_simple_platform([af], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s10")
    worker = await sup.start(task, account_id="acc-s10", client=fp)
    await _wait_until(lambda: len(fp.comments) == 1)
    await worker.wait_idle()

    # First seller says 4L -> FAIL
    s1_start = clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s1", text="con này 4 lít nha", started_at=s1_start, ended_at=clock.advance(1)))
    await worker.wait_idle()
    assert (await sup.get_state(task.task_id))["card"] is None

    # Then seller corrects: "à nhầm, 6 lít" -> replaces 4L with 6L -> PASS -> confirmation card
    s2_start = clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s2", text="à nhầm, 6 lít nha", started_at=s2_start, ended_at=clock.advance(1)))
    await worker.wait_idle()
    st = await sup.get_state(task.task_id)
    assert st["status"] == TaskState.AWAITING_CONFIRMATION
    assert st["card"] is not None and st["card"].total == 1_400_000
    assert any(f.value == 4.0 and f.status == "stale" for f in st["facts"])
    assert any(f.value == 6.0 and f.status == "verified" for f in st["facts"])
    await sup.stop_all()


async def test_s11_switched_pin_before_reply_does_not_misattribute_and_marks_reask():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-af", product_id="p-af", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={},
        price=1_380_000, original_price=1_500_000, stock=5, is_pinned=True, version=1,
    )
    k1 = CartItem(
        live_product_id="lp-k1", product_id="p-k1", name="Ấm siêu tốc K1",
        category="am_sieu_toc", attributes={},
        price=290_000, original_price=350_000, stock=10, is_pinned=False, version=1,
    )
    fp = _make_simple_platform([af, k1], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s11")
    worker = await sup.start(task, account_id="acc-s11", client=fp)
    await _wait_until(lambda: len(fp.comments) == 1)
    await worker.wait_idle()

    # Seller switches pin to K1, then replies "5,5 lít" without mentioning product name
    clock.advance(10)
    fp.pin("lp-k1")
    await asyncio.sleep(0.05)
    await worker.wait_idle()
    s_start = clock.advance(10)
    await sup.submit_speech(task.task_id, SellerSpeech(speech_id="s11", text="5,5 lít nha", started_at=s_start, ended_at=clock.advance(1)))
    await worker.wait_idle()

    st = await sup.get_state(task.task_id)
    assert st["facts"] == []
    assert "lp-af" in (st.get("reask_with_name") or [])
    assert st["card"] is None
    await sup.stop_all()


async def test_s12_accessory_same_name_is_ignored():
    clock = _Clock(T0)
    liner = CartItem(
        live_product_id="lp-liner", product_id="p-liner", name="Giấy lót nồi chiên không dầu 5,5 lít",
        category="Uncategorized", attributes={"capacity_liter": 5.5},
        price=50_000, original_price=70_000, stock=100, is_pinned=True, version=1,
    )
    fp = _make_simple_platform([liner], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s12")
    worker = await sup.start(task, account_id="acc-s12", client=fp)
    await worker.wait_idle()

    st = await sup.get_state(task.task_id)
    assert st["evaluations"]["lp-liner"]["category"] == "FAIL"
    assert st["card"] is None and fp.comments == [] and fp.orders_by_op == {}
    await sup.stop_all()


async def test_s13_auto_order_places_single_cod_order():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-s13", product_id="p-s13", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={"capacity_liter": 5.5},
        price=1_380_000, original_price=1_500_000, stock=5, is_pinned=True, version=1,
    )
    fp = _make_simple_platform([af], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s13", close_mode="auto_order")
    await sup.start(task, account_id="acc-s13", client=fp)
    await sup.wait(task.task_id, timeout=5)

    st = await sup.get_state(task.task_id)
    assert st["status"] == TaskState.ORDERED
    assert len(fp.orders_by_op) == 1
    assert fp.order_requests[0]["payment_method"] == "COD"
    assert fp.order_requests[0]["expected_total"] == 1_400_000


async def test_s14_order_timeout_reconciles_to_single_order():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-s14", product_id="p-s14", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={"capacity_liter": 5.5},
        price=1_380_000, original_price=1_500_000, stock=5, is_pinned=True, version=1,
    )
    fp = _make_simple_platform([af], clock)
    fp.order_side_effects = ["CREATE_THEN_NETWORK_ERROR"]
    sup = Supervisor(
        checkpointer=MemorySaver(serde=make_serde()),
        llm=FakeLlm(_realistic_llm),
        now=clock,
        order_retry_s=0.05,
    )
    task = _make_task("task_s14", close_mode="auto_order")
    await sup.start(task, account_id="acc-s14", client=fp)
    await sup.wait(task.task_id, timeout=5)

    st = await sup.get_state(task.task_id)
    assert st["status"] == TaskState.ORDERED
    assert len(fp.orders_by_op) == 1
    assert len(fp.order_requests) == 1  # Found via by-operation, never created a duplicate


async def test_s15_missing_ask_permission_asks_user_then_comments_on_approval():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-s15", product_id="p-s15", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={},
        price=1_380_000, original_price=1_500_000, stock=5, is_pinned=True, version=1,
    )
    fp = _make_simple_platform([af], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s15", ask_seller=False)
    worker = await sup.start(task, account_id="acc-s15", client=fp)
    await worker.wait_idle()

    st1 = await sup.get_state(task.task_id)
    assert st1["status"] == TaskState.ASKING_USER
    assert st1["user_question"]["data"]["permission"] == "ask_seller"
    assert fp.comments == []

    # Buyer approves ask_seller -> Agent immediately posts question
    await sup.submit_user_action(
        task.task_id,
        {"type": "USER_ANSWERED", "question_id": st1["user_question"]["question_id"], "answer": "yes", "grant_permission": "ask_seller"},
    )
    await _wait_until(lambda: len(fp.comments) == 1)
    await worker.wait_idle()
    assert (await sup.get_state(task.task_id))["status"] == TaskState.WAITING_REPLY
    await sup.stop_all()


async def test_s16_two_passing_candidates_picks_lowest_total():
    clock = _Clock(T0)
    expensive = CartItem(
        live_product_id="lp-exp", product_id="p-exp", name="Nồi chiên không dầu AF-600",
        category="noi_chien_khong_dau", attributes={"capacity_liter": 6.0},
        price=1_430_000, original_price=1_600_000, stock=5, is_pinned=True, version=1,
    )
    cheaper = CartItem(
        live_product_id="lp-cheap", product_id="p-cheap", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={"capacity_liter": 5.5},
        price=1_300_000, original_price=1_500_000, stock=5, is_pinned=False, version=1,
    )
    fp = _make_simple_platform([expensive, cheaper], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s16")
    worker = await sup.start(task, account_id="acc-s16", client=fp)
    await worker.wait_idle()

    st = await sup.get_state(task.task_id)
    assert st["status"] == TaskState.AWAITING_CONFIRMATION
    assert st["card"] is not None
    assert st["card"].live_product_id == "lp-cheap" and st["card"].total == 1_320_000
    await sup.stop_all()


async def test_s17_live_ended_with_no_candidate_ends_with_rejection_reasons():
    clock = _Clock(T0)
    wrong_cat = CartItem(
        live_product_id="lp-k1", product_id="p-k1", name="Ấm siêu tốc K1",
        category="am_sieu_toc", attributes={}, price=290_000, original_price=350_000, stock=10, is_pinned=True, version=1,
    )
    over_budget = CartItem(
        live_product_id="lp-af7", product_id="p-af7", name="Nồi chiên không dầu AF-700",
        category="noi_chien_khong_dau", attributes={"capacity_liter": 7.0},
        price=1_890_000, original_price=2_000_000, stock=5, is_pinned=False, version=1,
    )
    fp = _make_simple_platform([wrong_cat, over_budget], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s17")
    worker = await sup.start(task, account_id="acc-s17", client=fp)
    await worker.wait_idle()

    fp.end_live()
    await sup.wait(task.task_id, timeout=5)
    st = await sup.get_state(task.task_id)
    assert st["status"] == TaskState.ENDED
    assert st["card"] is None and fp.orders_by_op == {}
    reasons = st["reasons"]
    assert any("WRONG_CATEGORY" in r for r in reasons)
    assert any("OVER_BUDGET" in r for r in reasons)


async def test_s18_two_products_mentioned_in_one_utterance_attaches_no_fact():
    clock = _Clock(T0)
    af = CartItem(
        live_product_id="lp-af", product_id="p-af", name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau", attributes={},
        price=1_380_000, original_price=1_500_000, stock=5, is_pinned=True, version=1,
    )
    k1 = CartItem(
        live_product_id="lp-k1", product_id="p-k1", name="Ấm siêu tốc K1",
        category="am_sieu_toc", attributes={},
        price=290_000, original_price=350_000, stock=10, is_pinned=False, version=1,
    )
    fp = _make_simple_platform([af, k1], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_s18")
    worker = await sup.start(task, account_id="acc-s18", client=fp)
    await _wait_until(lambda: len(fp.comments) == 1)
    await worker.wait_idle()

    s_start = clock.advance(10)
    await sup.submit_speech(
        task.task_id,
        SellerSpeech(
            speech_id="s18",
            text="ấm siêu tốc K1 và nồi chiên AF-500 đều 5,5 lít nha",
            started_at=s_start,
            ended_at=clock.advance(2),
        ),
    )
    await worker.wait_idle()

    st = await sup.get_state(task.task_id)
    assert st["facts"] == []
    assert "SPEECH_UNRESOLVED" in st["reasons"]
    assert st["card"] is None
    await sup.stop_all()


async def test_quick_demo_uncategorized_catalog_flow_reaches_ordered():
    """Verifies P2's A11 Quick Demo catalog (category='Uncategorized') works end-to-end with P3's Agent."""
    clock = _Clock(T0)
    k1 = CartItem(
        live_product_id="lp-k1", product_id="p-k1", name="Ấm siêu tốc K1",
        category="Uncategorized", attributes={"capacity_liter": "1.7"},
        price=290_000, original_price=290_000, stock=20, is_pinned=True, version=1,
    )
    af500 = CartItem(
        live_product_id="lp-af500", product_id="p-af500", name="Nồi chiên không dầu AF-500",
        category="Uncategorized", attributes={},
        price=1_590_000, original_price=1_590_000, stock=5, is_pinned=False, version=1,
    )
    af700 = CartItem(
        live_product_id="lp-af700", product_id="p-af700", name="Nồi chiên AF-700",
        category="Uncategorized", attributes={"capacity_liter": "7", "warranty_months": "24"},
        price=1_890_000, original_price=1_890_000, stock=20, is_pinned=False, version=1,
    )
    fp = _make_simple_platform([k1, af500, af700], clock)
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()), llm=FakeLlm(_realistic_llm), now=clock)
    task = _make_task("task_quick_demo", max_total=1_500_000)
    worker = await sup.start(task, account_id="acc-qd", client=fp)
    await worker.wait_idle()

    # K1 is WRONG_CATEGORY, AF-700 is PASS category & spec (7L) but OVER_BUDGET (1.91M > 1.5M)
    st0 = await sup.get_state(task.task_id)
    assert st0["evaluations"]["lp-k1"]["category"] == "FAIL"
    assert st0["evaluations"]["lp-af500"]["category"] == "PASS"
    assert st0["evaluations"]["lp-af700"]["category"] == "PASS"
    assert st0["evaluations"]["lp-af700"]["budget"] == "FAIL"

    # Seller pins AF-500 -> Agent asks capacity -> seller says 5.5L -> seller launches LIVE200K -> card 1.41M -> confirm -> ORDERED
    clock.advance(5)
    fp.pin("lp-af500")
    await _wait_until(lambda: len(fp.comments) == 1)
    await worker.wait_idle()

    s_start = clock.advance(10)
    await sup.submit_speech(
        task.task_id,
        SellerSpeech(speech_id="s_qd", text="con này năm phẩy năm lít nha", started_at=s_start, ended_at=clock.advance(1.5)),
    )
    await worker.wait_idle()
    assert (await sup.get_state(task.task_id))["card"] is None  # 1_610_000 > 1_500_000

    clock.advance(5)
    fp.start_voucher(
        Voucher(
            voucher_id="d1000000-0000-4000-8000-000000000099",
            code="LIVE200K",
            type="FixedAmount",
            value=200_000,
            max_value=None,
            min_order_amount=1_000_000,
            starts_at=clock() - timedelta(seconds=5),
            ends_at=clock() + timedelta(hours=1),
            remaining=20,
            livestream_id=LIVE_ID,
            target_account_id=None,
            in_wallet=None,
        )
    )
    await _wait_until(lambda: bool(fp.my_cart))
    await worker.wait_idle()

    st_card = await sup.get_state(task.task_id)
    assert st_card["status"] == TaskState.AWAITING_CONFIRMATION
    assert st_card["card"].total == 1_410_000 and st_card["card"].offer.voucher_code == "LIVE200K"

    await sup.submit_user_action(task.task_id, {"type": "USER_CONFIRMED", "card_id": st_card["card"].card_id})
    await sup.wait(task.task_id, timeout=5)
    st_final = await sup.get_state(task.task_id)
    assert st_final["status"] == TaskState.ORDERED
    assert len(fp.orders_by_op) == 1
