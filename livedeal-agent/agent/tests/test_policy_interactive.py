"""Tests for flexible interactive policy, targeted product hunting, bundled questions, approx speech & scheduled lives."""
from datetime import UTC, datetime, timedelta

from livedeal.constraints import evaluate
from livedeal.gateway import ToolGateway, compose_question, question_allowed
from livedeal.graph import GraphDeps, build_graph, initial_state
from livedeal.llm import parse_request_flexible
from livedeal.models import (
    CartItem,
    InboxItem,
    Offer,
    PaymentDelegation,
    Question,
    Quote,
    QuoteLine,
    SellerSpeech,
    ShoppingTask,
    TaskState,
    WorldModel,
)
from livedeal.perception import EXTRACT_FACTS_PROMPT_ID
from livedeal.payment_demo import MoMoDemoPaymentProvider
from livedeal.policy import decide
from livedeal.runtime import TaskWorker
from tests.fakes import FakeLlm, FakePlatform

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
AF700_ID = "a1000000-0000-4000-8000-000000000004"


def _task(
    *,
    interactive: bool = True,
    target_lp_id: str | None = None,
    category: str | None = None,
    query: str = "nồi chiên không dầu",
    specs: list[dict] | None = None,
    max_total: int = 1_500_000,
    ask_seller: bool = True,
) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": "task_int",
        "liveId": LIVE_ID,
        "product": {
            "query": query,
            "category": category,
            "targetLiveProductId": target_lp_id,
        },
        "hard": {
            "maxTotalVnd": max_total,
            "specs": specs if specs is not None else [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": ask_seller, "addToCart": True, "placeOrder": True},
        "interactiveMode": interactive,
    })


def _item(lp_id: str, name: str, price: int, *, category: str | None = "Gia dụng", attrs: dict | None = None, pinned: bool = False) -> CartItem:
    return CartItem(
        live_product_id=lp_id,
        product_id=f"prod-{lp_id}",
        name=name,
        category=category,
        attributes=attrs or {},
        price=price,
        original_price=price + 100_000,
        stock=5,
        is_pinned=pinned,
        version=1,
    )


def _offer(lp_id: str, total: int) -> Offer:
    return Offer(
        quote=Quote(
            subtotal=total - 20_000,
            discount=0,
            shipping_fee=20_000,
            total=total,
            voucher_applied=None,
            reasons=[],
            expires_at=T0 + timedelta(minutes=5),
            lines=[QuoteLine(live_product_id=lp_id, unit_price=total - 20_000, quantity=1, stock=5, version=1)],
        ),
        voucher_code=None,
    )


def _state(task: ShoppingTask, items: list[CartItem], *, pinned: str | None = None, offers: dict | None = None, **extra):
    st = initial_state(task)
    st["world"] = WorldModel(cart={i.live_product_id: i for i in items}, pinned=pinned, live_status="live")
    st["offers"] = offers or {}
    st["evaluations"] = {
        i.live_product_id: evaluate(task, i, st["facts"], st["offers"][i.live_product_id].quote if i.live_product_id in st["offers"] else None).model_dump(mode="json")
        for i in items
    }
    st.update(extra)
    return st


def test_targeted_unpinned_product_asks_seller_directly():
    task = _task(target_lp_id=AF500_ID, interactive=True)
    af500 = _item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=False)
    af700 = _item(AF700_ID, "Nồi chiên không dầu AF-700", 1_450_000, pinned=True)
    st = _state(task, [af500, af700], pinned=AF700_ID)
    dec = decide(st, now=T0)
    assert dec.action == "ASK_SELLER"
    assert dec.live_product_id == AF500_ID
    assert dec.attribute == "capacity_liter"


def test_mismatched_shop_category_offers_named_product_for_buyer_selection():
    task = _task(category="may_xay_ca_phe", query="máy xay cà phê")
    grinder = _item(AF500_ID, "Máy xay cà phê ML2", 990000, category="Dụng cụ pha cà phê")
    accessory = _item(AF700_ID, "Cọ vệ sinh máy xay cà phê", 95000, category="Phụ kiện")
    state = _state(task, [grinder, accessory], pinned=AF700_ID, adaptive_mission=True)
    decision = decide(state, now=T0)
    assert decision.reason_code == "PICK_TARGET_PRODUCT"
    assert [c["liveProductId"] for c in decision.data["candidates"]] == [AF500_ID]


async def test_wrong_pin_requests_matching_cart_item_and_missing_attribute():
    task = _task()
    wanted = _item(AF500_ID, "Nồi chiên không dầu AF-500", 990_000)
    other = _item(AF700_ID, "Bình thủy tinh", 150_000, pinned=True)
    state = _state(task, [other, wanted], pinned=AF700_ID, adaptive_mission=True)
    decision = decide(state, now=T0)
    assert (decision.action, decision.live_product_id) == ("ASK_SELLER", AF500_ID)
    platform = FakePlatform()
    result, patch = await ToolGateway(platform, now=lambda: T0).ask_seller(state, wanted, decision.attribute)
    assert result.status == "SUCCESS"
    comment = patch["questions"][-1].text
    assert "ghim" in comment and wanted.name in comment and "lít" in comment
    assert other.name not in comment


def test_unpinned_open_requirement_offers_target_even_without_missing_registry_attributes():
    task = _task(query="túi tote", specs=[])
    task.unresolved_requirements = ["đựng vừa tập bản vẽ"]
    bag = _item(AF500_ID, "Túi tote vải bố", 220000)
    other = _item(AF700_ID, "Ví da", 150000, pinned=True)
    state = _state(task, [bag, other], pinned=AF700_ID, adaptive_mission=True)
    assert not state["evaluations"][AF500_ID]["missing"]
    decision = decide(state, now=T0)
    assert decision.reason_code == "PICK_TARGET_PRODUCT" and decision.live_product_id == AF500_ID


def test_interactive_unpinned_multiple_candidates_asks_user_to_pick():
    task = _task(interactive=True, category=None, query="nồi chiên")
    af500 = _item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=False)
    af700 = _item(AF700_ID, "Nồi chiên không dầu AF-700", 1_450_000, pinned=False)
    st = _state(task, [af500, af700], pinned=None)
    dec = decide(st, now=T0)
    assert dec.action == "ASK_USER"
    assert dec.reason_code == "PICK_TARGET_PRODUCT"
    assert len(dec.data["candidates"]) == 2


def test_bundled_question_combines_two_missing_specs_and_passes_guardrail():
    task = _task(
        target_lp_id=AF500_ID,
        specs=[
            {"key": "capacity_liter", "op": ">=", "value": 5},
            {"key": "warranty_months", "op": ">=", "value": 12},
        ],
    )
    af500 = _item(AF500_ID, "Nồi chiên AF-500", 1_390_000, pinned=False)
    st = _state(task, [af500], pinned=None)
    dec = decide(st, now=T0)
    assert dec.action == "ASK_SELLER"
    assert dec.attributes == ["capacity_liter", "warranty_months"]


async def test_compose_bundled_question_and_short_cooldown_after_answer():
    platform = FakePlatform()
    gw = ToolGateway(platform, llm=None, now=lambda: T0)
    af500 = _item(AF500_ID, "Nồi chiên AF-500", 1_390_000, pinned=False)
    text, src = await compose_question(None, af500, ["capacity_liter", "warranty_months"], [])
    assert src == "fallback"
    assert question_allowed(text, af500, ["capacity_liter", "warranty_months"])

    task = _task(target_lp_id=AF500_ID, specs=[{"key": "capacity_liter", "op": ">=", "value": 5}, {"key": "warranty_months", "op": ">=", "value": 12}])
    answered_q = Question(
        question_id="q1",
        live_product_id=AF500_ID,
        attribute="capacity_liter",
        attributes=["capacity_liter"],
        text="Shop ơi AF-500 dung tích bao nhiêu lít ạ?",
        asked_at=T0 - timedelta(seconds=6),  # < 30s default, > 5s post-answer cooldown
        status="answered",
    )
    st = _state(task, [af500], questions=[answered_q])
    res, _ = await gw.ask_seller(st, af500, "warranty_months")
    assert res.status == "SUCCESS"
    assert len(platform.comments) == 1


def test_interactive_over_budget_asks_user_options_once():
    task = _task(interactive=True, max_total=1_500_000)
    af500 = _item(AF500_ID, "Nồi chiên không dầu AF-500", 1_590_000, attrs={"capacity_liter": 5.5}, pinned=True)
    st = _state(task, [af500], pinned=AF500_ID, offers={AF500_ID: _offer(AF500_ID, 1_610_000)})
    dec = decide(st, now=T0)
    assert dec.action == "ASK_USER"
    assert dec.reason_code == "OVER_BUDGET_OPTIONS"
    assert dec.data["delta"] == 110_000

    # Once asked for that total, wait quietly for voucher or user reply
    st2 = {**st, "asked_over_budget": {AF500_ID: 1_610_000}}
    dec2 = decide(st2, now=T0)
    assert dec2.action == "WAIT"
    assert dec2.reason_code == "OVER_BUDGET_WAITING"


async def test_approx_speech_triggers_confirm_loop_and_user_accept_proposes():
    platform = FakePlatform()
    platform.pin(AF500_ID)
    llm = FakeLlm({
        EXTRACT_FACTS_PROMPT_ID: {
            "facts": [{
                "attribute": "capacity_liter",
                "value": 5.5,
                "unit": "lít",
                "quote": "tầm 5,5 lít",
                "certainty": "approx",
            }]
        }
    })
    task = _task(interactive=True, target_lp_id=AF500_ID, max_total=1_700_000)
    graph = build_graph(GraphDeps(client=platform, llm=llm, now=lambda: T0))
    snap = await platform.get_snapshot(LIVE_ID)

    # 1. Snapshot -> asks seller directly
    s1 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=T0)})
    assert s1["status"] == TaskState.WAITING_REPLY

    # 2. Seller gives approximate answer -> immediately asks buyer to confirm or re-ask!
    speech = SellerSpeech(
        speech_id="sp1",
        text="Nồi AF-500 này tầm 5,5 lít nha chị",
        started_at=T0 + timedelta(seconds=3),
        ended_at=T0 + timedelta(seconds=5),
        pinned_live_product_id=AF500_ID,
    )
    s2 = await graph.ainvoke({**s1, "item": InboxItem(kind="speech", payload=speech, received_at=T0 + timedelta(seconds=5))})
    assert s2["status"] == TaskState.ASKING_USER
    assert s2["user_question"]["reason_code"] == "CONFIRM_APPROX_FACT"

    # 3. Buyer accepts approx fact -> verified as user_confirmed_speech -> immediately proposes ConfirmCard!
    s3 = await graph.ainvoke({
        **s2,
        "item": InboxItem(
            kind="user",
            payload={"type": "USER_ANSWERED", "question_id": s2["user_question"]["question_id"], "choice": "accept"},
            received_at=T0 + timedelta(seconds=8),
        ),
    })
    assert s3["status"] == TaskState.AWAITING_CONFIRMATION
    assert s3["card"] is not None
    assert s3["card"].live_product_id == AF500_ID


async def test_delegated_mission_waits_for_live_voucher_then_pays_once():
    platform = FakePlatform(now=lambda: T0)
    platform.allowed_payment_methods.add("MoMo")
    voucher = next(iter(platform.vouchers.values())).model_copy(update={
        "code": "LIVE30K", "type": "FixedAmount", "value": 30_000, "min_order_amount": 200_000,
        "starts_at": T0 - timedelta(minutes=1), "ends_at": T0 + timedelta(hours=1),
    })
    platform.vouchers.clear()
    platform.update_item(AF500_ID, name="Túi tote đeo vai dáng rộng", price=319_000)
    task = _task(target_lp_id=AF500_ID, query="túi tote đeo vai dáng rộng", specs=[], max_total=310_000)
    task.close_mode = "auto_order"
    task.payment_delegation = PaymentDelegation(method="MoMo", max_amount_vnd=310_000, expires_at=T0 + timedelta(hours=1))
    graph = build_graph(GraphDeps(
        client=platform, llm=FakeLlm(), now=lambda: T0, dialogue_mode="adaptive",
        allowed_payment_methods={"MoMo"}, momo_provider=MoMoDemoPaymentProvider(now=lambda: T0, delegated_demo_paid=True),
    ))
    snapshot = await platform.get_snapshot(LIVE_ID)
    state = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snapshot, received_at=T0)})
    assert not state.get("user_question") and not platform.order_requests
    assert state["offers"][AF500_ID].quote.total == 339_000
    event = platform.start_voucher(voucher)
    state = await graph.ainvoke({**state, "item": InboxItem(kind="event", payload=event, received_at=T0)})
    assert state["status"] == TaskState.ORDERED
    order, = platform.orders_by_op.values()
    assert order.payment_status == "Paid" and order.payment_method == "MoMo"
    request, = platform.order_requests
    assert request["expected_total"] == 309_000 and request["voucher_code"] == "LIVE30K"


async def test_user_update_task_budget_mid_run_unlocks_card():
    platform = FakePlatform()
    platform.update_item(AF500_ID, attributes={"capacity_liter": 5.5}, is_pinned=True)
    task = _task(interactive=True, target_lp_id=AF500_ID, max_total=1_500_000)
    graph = build_graph(GraphDeps(client=platform, llm=FakeLlm(), now=lambda: T0))
    snap = await platform.get_snapshot(LIVE_ID)

    s1 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=T0)})
    assert s1["status"] == TaskState.ASKING_USER
    assert s1["user_question"]["reason_code"] == "OVER_BUDGET_OPTIONS"

    s2 = await graph.ainvoke({
        **s1,
        "item": InboxItem(
            kind="user",
            payload={"type": "USER_UPDATE_TASK", "max_total_vnd": 1_650_000},
            received_at=T0 + timedelta(seconds=5),
        ),
    })
    assert s2["status"] == TaskState.AWAITING_CONFIRMATION
    assert s2["card"] is not None
    assert s2["card"].total == 1_560_000  # 1.590.000 - 50.000 (SHOP5) + 20.000 ship


async def test_scheduled_live_waits_for_live_started_before_listening():
    platform = FakePlatform()
    platform.live = platform.live.model_copy(update={"status": "scheduled", "started_at": None})
    task = _task(interactive=True, target_lp_id=AF500_ID)
    graph = build_graph(GraphDeps(client=platform, llm=FakeLlm(), now=lambda: T0))
    worker = TaskWorker(task, graph, platform, stt=None, now=lambda: T0)

    snap = await platform.get_snapshot(LIVE_ID)
    s1 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=T0)})
    assert s1["status"] == TaskState.SCHEDULED
    assert platform.media_token_calls == 0
    assert worker is not None


async def test_open_category_flexible_parse_and_match():
    draft = await parse_request_flexible(None, "son môi màu đỏ dưới 350k")
    assert draft.max_total_vnd == 350_000
    assert "son" in draft.product_query.lower()

    task = _task(interactive=True, category=None, query="son môi đỏ", specs=[], max_total=400_000)
    lip = _item("lp-lip", "Son môi lì đỏ cam 3CE", 290_000, category="Mỹ phẩm")
    other = _item("lp-case", "Hộp đựng son môi mini", 90_000, category="Phụ kiện")
    assert evaluate(task, lip, [], None).category == "PASS"
    assert evaluate(task, other, [], None).category == "FAIL"


async def test_confirm_quote_is_shown_to_the_buyer_with_the_approx_quote():
    from livedeal.console_runtime import adapt_state_for_console
    from livedeal.perception import UNDERSTAND_PROMPT_ID

    platform = FakePlatform(now=lambda: T0)
    platform.pin(AF500_ID)
    llm = FakeLlm({
        UNDERSTAND_PROMPT_ID: [
            {
                "acts": [{
                    "kind": "approx",
                    "live_product_id": AF500_ID,
                    "attribute": "capacity_liter",
                    "value": 5.5,
                    "unit": "lít",
                    "quote": "tầm 5,5 lít",
                    "speech_ids": ["sp1"],
                }],
                "next_action": {"type": "wait", "wait_s": 10, "reason": "chờ xem thêm"},
            },
            {
                "acts": [{
                    "kind": "confirm",
                    "live_product_id": AF500_ID,
                    "attribute": "capacity_liter",
                    "quote": "đúng rồi em",
                    "speech_ids": ["sp2"],
                }],
                "next_action": None,
            },
        ],
    })
    task = _task(interactive=True, target_lp_id=AF500_ID, max_total=1_700_000)
    clock = [T0]
    graph = build_graph(GraphDeps(client=platform, llm=llm, now=lambda: clock[0], dialogue_mode="adaptive"))
    snap = await platform.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock[0])})

    # 1. Seller says approx "tầm 5,5 lít" -> observation recorded, wait chosen
    clock[0] = T0 + timedelta(seconds=10)
    sp1 = SellerSpeech(speech_id="sp1", text="con này tầm 5,5 lít nha", started_at=clock[0], ended_at=clock[0] + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({**s0, "item": InboxItem(kind="speech", payload=sp1, received_at=clock[0])})
    assert len(s1["pending_approx"]) == 1
    obs_id = s1["pending_approx"][0]["observation_id"]

    # 2. Seller gives short confirmation "đúng rồi em" -> NEVER creates a verified fact; attaches confirm_quote and surfaces to buyer
    clock[0] = T0 + timedelta(seconds=20)
    sp2 = SellerSpeech(speech_id="sp2", text="đúng rồi em", started_at=clock[0], ended_at=clock[0] + timedelta(seconds=1), epoch="ep1", seq=2)
    s2 = await graph.ainvoke({**s1, "item": InboxItem(kind="speech", payload=sp2, received_at=clock[0])})
    assert not any(f.source == "seller_speech" and f.status == "verified" for f in s2["facts"])
    assert s2["pending_approx"][0]["confirm_quote"] == "đúng rồi em"
    assert s2["status"] == TaskState.ASKING_USER
    assert s2["user_question"]["reason_code"] == "CONFIRM_APPROX_FACT"
    assert s2["user_question"]["data"]["confirm_quote"] == "đúng rồi em"
    assert s2["user_question"]["data"]["observation"]["observation_id"] == obs_id

    view = adapt_state_for_console(s2)
    assert "tầm 5,5 lít" in view["question_for_user"]["text"]
    assert "đúng rồi em" in view["question_for_user"]["text"]


async def test_buyer_accept_creates_user_confirmed_speech_fact():
    from livedeal.perception import UNDERSTAND_PROMPT_ID

    platform = FakePlatform(now=lambda: T0)
    platform.pin(AF500_ID)
    llm = FakeLlm({
        UNDERSTAND_PROMPT_ID: [{
            "acts": [{
                "kind": "confirm",
                "live_product_id": AF500_ID,
                "attribute": "capacity_liter",
                "quote": "đúng rồi em",
                "speech_ids": ["sp2"],
            }],
            "next_action": None,
        }],
    })
    task = _task(interactive=True, target_lp_id=AF500_ID, max_total=1_700_000)
    clock = [T0 + timedelta(seconds=20)]
    graph = build_graph(GraphDeps(client=platform, llm=llm, now=lambda: clock[0], dialogue_mode="adaptive"))
    snap = await platform.get_snapshot(LIVE_ID)
    st0 = initial_state(task)
    st0["pending_approx"] = [{
        "observation_id": "obs_c1",
        "live_product_id": AF500_ID,
        "attribute": "capacity_liter",
        "value": 5.5,
        "quote": "tầm 5,5 lít",
        "speech_id": "sp1",
        "observed_at": (T0 + timedelta(seconds=10)).isoformat(),
    }]
    s0 = await graph.ainvoke({**st0, "item": InboxItem(kind="snapshot", payload=snap, received_at=T0)})
    s1 = await graph.ainvoke({
        **s0,
        "item": InboxItem(
            kind="user",
            payload={"type": "USER_ANSWERED", "question_id": s0["user_question"]["question_id"], "choice": "accept"},
            received_at=clock[0],
        ),
    })
    assert any(f.source == "user_confirmed_speech" and f.status == "verified" and f.value == 5.5 for f in s1["facts"])
    assert s1["card"] is not None


async def test_confirm_without_observation_changes_nothing():
    from livedeal.perception import UNDERSTAND_PROMPT_ID

    platform = FakePlatform(now=lambda: T0)
    platform.pin(AF500_ID)
    llm = FakeLlm({
        UNDERSTAND_PROMPT_ID: {
            "acts": [{"kind": "confirm", "live_product_id": AF500_ID, "attribute": "capacity_liter", "quote": "đúng rồi em", "speech_ids": ["sp1"]}],
            "next_action": {"type": "wait", "wait_s": 0, "reason": "no obs"},
        },
    })
    task = _task(interactive=True, target_lp_id=AF500_ID, max_total=1_700_000)
    clock = [T0]
    graph = build_graph(GraphDeps(client=platform, llm=llm, now=lambda: clock[0], dialogue_mode="adaptive"))
    snap = await platform.get_snapshot(LIVE_ID)
    s0 = await graph.ainvoke({**initial_state(task), "item": InboxItem(kind="snapshot", payload=snap, received_at=clock[0])})

    clock[0] = T0 + timedelta(seconds=15)
    sp = SellerSpeech(speech_id="sp1", text="đúng rồi em", started_at=clock[0], ended_at=clock[0] + timedelta(seconds=1), epoch="ep1", seq=1)
    s1 = await graph.ainvoke({**s0, "item": InboxItem(kind="speech", payload=sp, received_at=clock[0])})
    assert s1["facts"] == []
    assert s1["pending_approx"] == []
    assert s1["card"] is None


async def test_confirm_after_pin_change_is_not_attached():
    from livedeal.perception import UNDERSTAND_PROMPT_ID

    platform = FakePlatform(now=lambda: T0)
    platform.pin(AF500_ID)
    llm = FakeLlm({
        UNDERSTAND_PROMPT_ID: {
            "acts": [{"kind": "confirm", "live_product_id": AF500_ID, "attribute": "capacity_liter", "quote": "đúng rồi em", "speech_ids": ["sp2"]}],
            "next_action": {"type": "wait", "wait_s": 0, "reason": "wait"},
        },
    })
    task = _task(interactive=False, target_lp_id=None, max_total=1_700_000)
    clock = [T0]
    graph = build_graph(GraphDeps(client=platform, llm=llm, now=lambda: clock[0], dialogue_mode="adaptive"))
    snap = await platform.get_snapshot(LIVE_ID)
    st0 = initial_state(task)
    st0["pending_approx"] = [{
        "observation_id": "obs_pin",
        "live_product_id": AF500_ID,
        "attribute": "capacity_liter",
        "value": 5.5,
        "quote": "tầm 5,5 lít",
        "speech_id": "sp1",
        "observed_at": (T0 + timedelta(seconds=5)).isoformat(),
    }]
    s0 = await graph.ainvoke({**st0, "item": InboxItem(kind="snapshot", payload=snap, received_at=clock[0])})
    # Pin changed at T0+10s to K1 and back to AF500 at T0+12s -> pin changed since obs_at (T0+5s)!
    s0["world"].pinned_history.append((T0 + timedelta(seconds=10), "a1000000-0000-4000-8000-000000000001"))
    s0["world"].pinned_history.append((T0 + timedelta(seconds=12), AF500_ID))

    clock[0] = T0 + timedelta(seconds=20)
    sp2 = SellerSpeech(speech_id="sp2", text="đúng rồi em", started_at=clock[0], ended_at=clock[0] + timedelta(seconds=1), epoch="ep1", seq=2)
    s1 = await graph.ainvoke({**s0, "item": InboxItem(kind="speech", payload=sp2, received_at=clock[0])})
    assert "confirm_quote" not in s1["pending_approx"][0]
