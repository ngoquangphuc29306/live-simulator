from datetime import UTC, datetime, timedelta

from livedeal.constraints import evaluate
from livedeal.graph import initial_state
from livedeal.models import CartItem, ConfirmCard, Fact, Offer, Question, Quote, QuoteLine, ShoppingTask, TaskState, WorldModel
from livedeal.policy import decide

T0 = datetime(2026, 11, 27, 9, 10, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
AF700_ID = "a1000000-0000-4000-8000-000000000004"


def make_task(
    *,
    close_mode: str = "confirm_first",
    ask_seller: bool = True,
    add_to_cart: bool = True,
    place_order: bool = True,
    max_total: int = 1_500_000,
    max_questions: int = 3,
) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": "task_pol",
        "liveId": LIVE_ID,
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": max_total, "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": [],
        "quantity": 1,
        "closeMode": close_mode,
        "permissions": {"askSeller": ask_seller, "addToCart": add_to_cart, "placeOrder": place_order},
        "limits": {"maxQuestions": max_questions, "questionCooldownS": 30},
    })


def make_item(lp_id: str, name: str, price: int, *, attrs: dict | None = None, pinned: bool = False) -> CartItem:
    return CartItem(
        live_product_id=lp_id,
        product_id=f"prod-{lp_id}",
        name=name,
        category="noi_chien_khong_dau",
        attributes=attrs or {},
        price=price,
        original_price=price + 100_000,
        stock=5,
        is_pinned=pinned,
        version=1,
    )


def make_offer(lp_id: str, total: int, voucher_code: str | None = None) -> Offer:
    return Offer(
        quote=Quote(
            subtotal=total - 20_000,
            discount=0,
            shipping_fee=20_000,
            total=total,
            voucher_applied=voucher_code,
            reasons=[],
            expires_at=T0 + timedelta(minutes=5),
            lines=[QuoteLine(live_product_id=lp_id, unit_price=total - 20_000, quantity=1, stock=5, version=1)],
        ),
        voucher_code=voucher_code,
    )


def build_state(
    task: ShoppingTask,
    items: list[CartItem],
    *,
    pinned: str | None = None,
    facts: list[Fact] | None = None,
    offers: dict[str, Offer] | None = None,
    **overrides,
):
    st = initial_state(task)
    st["world"] = WorldModel(
        cart={i.live_product_id: i for i in items},
        pinned=pinned,
        live_status="live",
    )
    st["facts"] = facts or []
    st["offers"] = offers or {}
    st["evaluations"] = {
        i.live_product_id: evaluate(
            task,
            i,
            st["facts"],
            st["offers"][i.live_product_id].quote if i.live_product_id in st["offers"] else None,
        ).model_dump(mode="json")
        for i in items
    }
    st.update(overrides)
    return st


def test_unknown_spec_on_pinned_item_asks():
    task = make_task()
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=True)
    st = build_state(task, [af500], pinned=AF500_ID)
    dec = decide(st, now=T0)
    assert dec.action == "ASK_SELLER"
    assert dec.live_product_id == AF500_ID
    assert dec.attribute == "capacity_liter"


def test_unknown_spec_on_unpinned_item_does_not_ask():
    task = make_task()
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=False)
    st = build_state(task, [af500], pinned=None)
    dec = decide(st, now=T0)
    assert dec.action == "WAIT"


def test_pass_candidate_closes_before_asking_other():
    task = make_task(close_mode="confirm_first")
    # AF500 is pinned and missing capacity, while AF700 is unpinned but already satisfies everything in budget
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=True)
    af700 = make_item(AF700_ID, "Nồi chiên không dầu AF-700", 1_450_000, attrs={"capacity_liter": 7}, pinned=False)
    offer = make_offer(AF700_ID, 1_470_000)
    st = build_state(task, [af500, af700], pinned=AF500_ID, offers={AF700_ID: offer})
    dec = decide(st, now=T0)
    assert dec.action == "PROPOSE"
    assert dec.live_product_id == AF700_ID


def test_without_permission_asks_user():
    task = make_task(ask_seller=False)
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=True)
    st = build_state(task, [af500], pinned=AF500_ID)
    dec = decide(st, now=T0)
    assert dec.action == "ASK_USER"
    assert dec.data.get("permission") == "ask_seller"


def test_confirm_first_proposes():
    task = make_task(close_mode="confirm_first")
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, attrs={"capacity_liter": 5.5}, pinned=True)
    offer = make_offer(AF500_ID, 1_410_000)
    st = build_state(task, [af500], pinned=AF500_ID, offers={AF500_ID: offer})
    dec = decide(st, now=T0)
    assert dec.action == "PROPOSE"
    assert dec.live_product_id == AF500_ID
    assert dec.offer is not None and dec.offer.quote.total == 1_410_000


def test_auto_order_places():
    task = make_task(close_mode="auto_order")
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, attrs={"capacity_liter": 5.5}, pinned=True)
    offer = make_offer(AF500_ID, 1_410_000)
    st = build_state(task, [af500], pinned=AF500_ID, offers={AF500_ID: offer})
    dec = decide(st, now=T0)
    assert dec.action == "PLACE_ORDER"
    assert dec.live_product_id == AF500_ID


def test_over_budget_waits():
    task = make_task(max_total=1_500_000)
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_590_000, attrs={"capacity_liter": 5.5}, pinned=True)
    offer = make_offer(AF500_ID, 1_610_000)
    st = build_state(task, [af500], pinned=AF500_ID, offers={AF500_ID: offer})
    dec = decide(st, now=T0)
    assert dec.action == "WAIT"
    assert dec.reason_code == "OVER_BUDGET_WAITING"


def test_ordered_stops():
    task = make_task()
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, attrs={"capacity_liter": 5.5}, pinned=True)
    offer = make_offer(AF500_ID, 1_410_000)
    st = build_state(
        task,
        [af500],
        pinned=AF500_ID,
        offers={AF500_ID: offer},
        status=TaskState.ORDERED,
        order={"orderId": "ord-1", "status": "Pending"},
    )
    dec = decide(st, now=T0)
    assert dec.action == "STOP"
    assert dec.reason_code == "ALREADY_ORDERED"


def test_out_of_questions_notifies_once():
    task = make_task(max_questions=2)
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=True)
    asked = [
        Question(question_id="q1", live_product_id=AF500_ID, attribute="capacity_liter", text="?", asked_at=T0 - timedelta(minutes=3), status="timeout"),
        Question(question_id="q2", live_product_id=AF500_ID, attribute="capacity_liter", text="?", asked_at=T0 - timedelta(minutes=1), status="timeout"),
    ]
    st = build_state(task, [af500], pinned=AF500_ID, questions=asked, notified_out_of_questions=False)
    dec1 = decide(st, now=T0)
    assert dec1.action == "NOTIFY" and dec1.reason_code == "OUT_OF_QUESTIONS"

    st2 = {**st, "notified_out_of_questions": True}
    dec2 = decide(st2, now=T0)
    assert dec2.action == "WAIT" and dec2.reason_code == "OUT_OF_QUESTIONS_WAITING"


def test_active_unchanged_card_waits_without_duplicate():
    task = make_task()
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, attrs={"capacity_liter": 5.5}, pinned=True)
    offer = make_offer(AF500_ID, 1_410_000)
    card = ConfirmCard(card_id="c1", live_product_id=AF500_ID, offer=offer, total=1_410_000, expires_at=T0 + timedelta(minutes=5))
    st = build_state(task, [af500], pinned=AF500_ID, offers={AF500_ID: offer}, card=card, status=TaskState.AWAITING_CONFIRMATION)
    dec = decide(st, now=T0)
    assert dec.action == "WAIT" and dec.reason_code == "AWAITING_CONFIRMATION"


def test_a_declined_permission_waits_instead_of_asking_again():
    task = make_task(ask_seller=False)
    af500 = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, pinned=True)
    st = build_state(task, [af500], pinned=AF500_ID, declined_permissions=["ask_seller"])
    dec = decide(st, now=T0)
    assert dec.action == "WAIT" and dec.reason_code == "DECLINED_ASK_SELLER"

    auto = make_task(close_mode="auto_order", place_order=False)
    ready = make_item(AF500_ID, "Nồi chiên không dầu AF-500", 1_390_000, attrs={"capacity_liter": 5.5}, pinned=True)
    st = build_state(auto, [ready], pinned=AF500_ID, offers={AF500_ID: make_offer(AF500_ID, 1_410_000)},
                     declined_permissions=["place_order"])
    dec = decide(st, now=T0)
    assert dec.action == "WAIT" and dec.reason_code == "DECLINED_PLACE_ORDER"
