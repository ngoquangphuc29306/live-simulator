"""Tests for Phase 3: ActionSpace, guard/legacy_dialogue, ActionOutcome, blocked_actions lifecycle, and validator."""
from datetime import UTC, datetime, timedelta

import pytest

from livedeal.constraints import evaluate
from livedeal.graph import initial_state
from livedeal.models import (
    CartItem,
    ConfirmCard,
    Decision,
    Offer,
    Question,
    Quote,
    QuoteLine,
    ShoppingTask,
    TaskState,
    Voucher,
    WorldModel,
)
from livedeal.policy import (
    OUTCOME_RULES,
    ActionSpace,
    ProposedAction,
    action_key,
    decide,
    guard,
    legacy_dialogue,
    make_outcome,
    refresh_blocked,
    validate_dialogue_action,
)

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"


def _task(
    *,
    target_lp: str | None = None,
    interactive: bool = False,
    ask_seller: bool = True,
    place_order: bool = True,
    close_mode: str = "confirm_first",
    max_questions: int = 3,
    specs: list[dict] | None = None,
) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": "task_as",
        "liveId": LIVE_ID,
        "product": {
            "query": "nồi chiên không dầu",
            "category": "noi_chien_khong_dau",
            "targetLiveProductId": target_lp,
        },
        "hard": {
            "maxTotalVnd": 1_500_000,
            "specs": specs
            if specs is not None
            else [
                {"key": "capacity_liter", "op": ">=", "value": 5},
                {"key": "warranty_months", "op": ">=", "value": 12},
            ],
        },
        "soft": [],
        "quantity": 1,
        "closeMode": close_mode,
        "permissions": {"askSeller": ask_seller, "addToCart": True, "placeOrder": place_order},
        "limits": {"maxQuestions": max_questions, "questionCooldownS": 30},
        "interactiveMode": interactive,
    })


def _item(lp_id: str, name: str, price: int = 1_300_000, *, attrs: dict | None = None, pinned: bool = False, stock: int = 5) -> CartItem:
    return CartItem(
        live_product_id=lp_id,
        product_id=f"prod-{lp_id}",
        name=name,
        category="noi_chien_khong_dau",
        attributes=attrs or {},
        price=price,
        original_price=price + 100_000,
        stock=stock,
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


def _state(task: ShoppingTask, items: list[CartItem], *, pinned: str | None = None, offers: dict | None = None, vouchers: dict | None = None, **extra):
    st = initial_state(task)
    st["world"] = WorldModel(
        cart={i.live_product_id: i for i in items},
        pinned=pinned,
        live_vouchers=vouchers or {},
        live_status="live",
    )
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
    st.update(extra)
    return st


# --- Task 3.1 ---

def test_space_lists_every_eligible_product_and_attribute_not_one_target():
    # Two eligible items (allowed_unpinned + pinned) both pass constraints -> both appear in ActionSpace
    task = _task(interactive=True)
    u_item = _item("lp_allowed", "Nồi AF-500", attrs={"warranty_months": 12}, pinned=False)
    p_item = _item("lp_pinned", "Nồi AF-700", attrs={"capacity_liter": 6}, pinned=True)
    st = _state(task, [u_item, p_item], pinned="lp_pinned", allowed_unpinned_ids=["lp_allowed"])

    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    assert {p.live_product_id for p in space.products} == {"lp_allowed", "lp_pinned"}
    assert {c.action_key for c in space.candidates if c.status == "available"} >= {
        "ask_seller:lp_allowed:capacity_liter",
        "ask_seller:lp_pinned:warranty_months",
    }


def test_unpinned_untargeted_item_is_never_in_space():
    task = _task()
    p_item = _item("lp_pinned", "Nồi AF-500", pinned=True)
    other = _item("lp_other", "Nồi AF-900", pinned=False)
    st = _state(task, [p_item, other], pinned="lp_pinned")

    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    assert [p.live_product_id for p in space.products] == ["lp_pinned"]
    assert all(c.live_product_id != "lp_other" for c in space.candidates)


def test_space_shows_blocked_candidates_with_reason_and_retry_time():
    task = _task(specs=[{"key": "capacity_liter", "op": ">=", "value": 5}])
    p_item = _item("lp_pinned", "Nồi AF-500", pinned=True)
    recent_q = Question(
        question_id="q1",
        live_product_id="lp_pinned",
        attribute="warranty_months",
        text="?",
        asked_at=T0 - timedelta(seconds=10),
        status="timeout",
    )
    st = _state(task, [p_item], pinned="lp_pinned", questions=[recent_q])

    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    cand = next(c for c in space.candidates if c.action_key == "ask_seller:lp_pinned:capacity_liter")
    assert cand.status == "blocked"
    assert cand.outcome is not None
    assert cand.outcome["code"] == "COOLDOWN"
    assert cand.outcome["retry"] == "transient"
    assert cand.outcome["retry_at"] == (T0 + timedelta(seconds=20)).isoformat()


@pytest.mark.parametrize(
    "case_name, expected_action, expected_reason",
    [
        ("pinned_missing", "ASK_SELLER", "MISSING_HARD_SPEC"),
        ("unpinned_missing", "WAIT", "WATCHING"),
        ("no_perm", "ASK_USER", "NEED_PERMISSION_ASK_SELLER"),
        ("declined_perm", "WAIT", "DECLINED_ASK_SELLER"),
        ("confirm_first_pass", "PROPOSE", "CONFIRM_FIRST_MATCH"),
        ("auto_order_pass", "PLACE_ORDER", "AUTO_ORDER_MATCH"),
        ("over_budget_legacy", "WAIT", "OVER_BUDGET_WAITING"),
        ("over_budget_interactive", "ASK_USER", "OVER_BUDGET_OPTIONS"),
        ("out_of_questions", "NOTIFY", "OUT_OF_QUESTIONS"),
        ("out_of_questions_interactive", "ASK_USER", "OUT_OF_QUESTIONS_OPTIONS"),
        ("approx_obs_interactive", "ASK_USER", "CONFIRM_APPROX_FACT"),
        ("pick_target_interactive", "ASK_USER", "PICK_TARGET_PRODUCT"),
        ("cooldown_wait", "WAIT", "QUESTION_COOLDOWN"),
        ("waiting_reply", "WAIT", "WAITING_REPLY"),
    ],
)
def test_decide_is_unchanged(case_name: str, expected_action: str, expected_reason: str):
    single_spec = [{"key": "capacity_liter", "op": ">=", "value": 5}]
    if case_name == "pinned_missing":
        st = _state(_task(specs=single_spec), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    elif case_name == "unpinned_missing":
        st = _state(_task(specs=single_spec), [_item("lp1", "AF-500", pinned=False)], pinned=None)
    elif case_name == "no_perm":
        st = _state(_task(specs=single_spec, ask_seller=False), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    elif case_name == "declined_perm":
        st = _state(_task(specs=single_spec, ask_seller=False), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", declined_permissions=["ask_seller"])
    elif case_name == "confirm_first_pass":
        st = _state(_task(specs=single_spec), [_item("lp1", "AF-500", attrs={"capacity_liter": 5.5}, pinned=True)], pinned="lp1", offers={"lp1": _offer("lp1", 1_320_000)})
    elif case_name == "auto_order_pass":
        st = _state(_task(specs=single_spec, close_mode="auto_order"), [_item("lp1", "AF-500", attrs={"capacity_liter": 5.5}, pinned=True)], pinned="lp1", offers={"lp1": _offer("lp1", 1_320_000)})
    elif case_name == "over_budget_legacy":
        st = _state(_task(specs=single_spec), [_item("lp1", "AF-500", price=1_600_000, attrs={"capacity_liter": 5.5}, pinned=True)], pinned="lp1", offers={"lp1": _offer("lp1", 1_620_000)})
    elif case_name == "over_budget_interactive":
        st = _state(_task(specs=single_spec, interactive=True), [_item("lp1", "AF-500", price=1_600_000, attrs={"capacity_liter": 5.5}, pinned=True)], pinned="lp1", offers={"lp1": _offer("lp1", 1_620_000)})
    elif case_name == "out_of_questions":
        qs = [Question(question_id=f"q{i}", live_product_id="lp1", attribute="capacity_liter", text="?", asked_at=T0 - timedelta(minutes=3 - i), status="timeout") for i in range(2)]
        st = _state(_task(specs=single_spec, max_questions=2), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", questions=qs)
    elif case_name == "out_of_questions_interactive":
        qs = [Question(question_id=f"q{i}", live_product_id="lp1", attribute="capacity_liter", text="?", asked_at=T0 - timedelta(minutes=3 - i), status="timeout") for i in range(2)]
        st = _state(_task(specs=single_spec, max_questions=2, interactive=True), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", questions=qs)
    elif case_name == "approx_obs_interactive":
        obs = [{"observation_id": "obs1", "live_product_id": "lp1", "attribute": "capacity_liter", "value": 5.5, "quote": "tầm 5,5 lít", "speech_id": "s1", "observed_at": T0.isoformat()}]
        st = _state(_task(specs=single_spec, interactive=True), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", pending_approx=obs)
    elif case_name == "pick_target_interactive":
        st = _state(_task(specs=single_spec, interactive=True), [_item("lp1", "AF-500"), _item("lp2", "AF-700")], pinned=None)
    elif case_name == "cooldown_wait":
        qs = [Question(question_id="q1", live_product_id="lp1", attribute="warranty_months", text="?", asked_at=T0 - timedelta(seconds=10), status="timeout")]
        st = _state(_task(specs=single_spec), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", questions=qs)
    else:  # waiting_reply
        qs = [Question(question_id="q1", live_product_id="lp1", attribute="capacity_liter", text="?", asked_at=T0 - timedelta(seconds=5), status="waiting")]
        st = _state(_task(specs=single_spec), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", questions=qs)

    dec = decide(st, now=T0)
    assert dec.action == expected_action
    assert dec.reason_code == expected_reason


def test_signature_ignores_price_and_voucher_changes():
    task = _task(specs=[{"key": "capacity_liter", "op": ">=", "value": 5}])
    st1 = _state(task, [_item("lp1", "AF-500", price=1_590_000, pinned=True), _item("lp2", "AF-700", price=1_200_000)], pinned="lp1")
    v = Voucher(
        voucher_id="v1", code="LIVE200K", type="FixedAmount", value=200_000, max_value=None,
        min_order_amount=1_000_000, starts_at=T0 - timedelta(minutes=1), ends_at=T0 + timedelta(hours=1),
        remaining=10, livestream_id=LIVE_ID, target_account_id=None, in_wallet=None,
    )
    st2 = _state(
        task,
        [_item("lp1", "AF-500", price=1_290_000, pinned=True), _item("lp2", "AF-700", price=990_000, stock=0)],
        pinned="lp1",
        vouchers={"LIVE200K": v},
    )
    sp1 = guard(st1, now=T0)
    sp2 = guard(st2, now=T0)
    assert isinstance(sp1, ActionSpace) and isinstance(sp2, ActionSpace)
    assert sp1.signature() == sp2.signature()


def test_signature_changes_when_pin_moves_into_or_out_of_space():
    task = _task(target_lp="lp1", specs=[{"key": "capacity_liter", "op": ">=", "value": 5}])
    st1 = _state(task, [_item("lp1", "AF-500", pinned=True), _item("lp2", "AF-700", pinned=False)], pinned="lp1")
    st2 = _state(task, [_item("lp1", "AF-500", pinned=False), _item("lp2", "AF-700", pinned=True)], pinned="lp2")
    sp1 = guard(st1, now=T0)
    sp2 = guard(st2, now=T0)
    assert isinstance(sp1, ActionSpace) and isinstance(sp2, ActionSpace)
    assert sp1.signature() != sp2.signature()


# --- Task 3.2 ---

def test_transient_block_expires_at_retry_at():
    st = _state(_task(), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    ak = action_key("ask_seller", "lp1", ["capacity_liter"])
    out = make_outcome(ak, "gateway", "COOLDOWN_ACTIVE", state=st, now=T0, retry_after_s=15)
    assert out["retry"] == "transient"
    assert ak in refresh_blocked({ak: out}, st, now=T0 + timedelta(seconds=14))
    assert ak not in refresh_blocked({ak: out}, st, now=T0 + timedelta(seconds=15))


def test_on_change_block_clears_when_pin_changes():
    st1 = _state(_task(), [_item("lp1", "AF-500"), _item("lp2", "AF-700", pinned=True)], pinned="lp2")
    ak = action_key("ask_seller", "lp1", ["capacity_liter"])
    out = make_outcome(ak, "gateway", "ITEM_NOT_PINNED", state=st1, now=T0)
    assert out["retry"] == "on_change" and out["clears_on"] == ["pinned"]
    assert ak in refresh_blocked({ak: out}, st1, now=T0 + timedelta(seconds=5))

    st2 = _state(_task(), [_item("lp1", "AF-500", pinned=True), _item("lp2", "AF-700")], pinned="lp1")
    assert ak not in refresh_blocked({ak: out}, st2, now=T0 + timedelta(seconds=5))


def test_on_change_block_clears_when_permission_granted():
    st1 = _state(_task(ask_seller=False), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    ak = action_key("ask_seller", "lp1", ["capacity_liter"])
    out = make_outcome(ak, "gateway", "PERMISSION_DENIED", state=st1, now=T0)
    assert ak in refresh_blocked({ak: out}, st1, now=T0 + timedelta(seconds=5))

    st2 = _state(_task(ask_seller=True), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    assert ak not in refresh_blocked({ak: out}, st2, now=T0 + timedelta(seconds=5))


def test_permanent_block_survives_state_changes():
    st1 = _state(_task(), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    ak = action_key("ask_seller", "lp1", ["capacity_liter"])
    out = make_outcome(ak, "gateway", "MAX_QUESTIONS_REACHED", state=st1, now=T0)
    assert out["retry"] == "permanent"

    st2 = _state(_task(), [_item("lp1", "AF-500", pinned=False)], pinned=None)
    assert ak in refresh_blocked({ak: out}, st2, now=T0 + timedelta(hours=1))


def test_every_known_code_has_a_rule():
    expected_codes = {
        "NO_PERMISSION", "COOLDOWN", "NO_QUESTIONS_LEFT", "ATTRIBUTE_ASKED_TWICE",
        "NOT_IN_SPACE", "PARAM_OUT_OF_RANGE", "BLOCKED",
        "COOLDOWN_ACTIVE", "MAX_QUESTIONS_REACHED", "MAX_ATTRIBUTE_QUESTIONS", "TASK_STOPPED",
        "PERMISSION_DENIED", "ITEM_NOT_PINNED",
        "RATE_LIMITED", "NETWORK_ERROR", "LIVE_ENDED", "SCOPE_MISSING",
        "GRANT_REVOKED", "GRANT_EXPIRED", "GRANT_INVALID",
    }
    assert expected_codes <= set(OUTCOME_RULES.keys())


# --- Task 3.3 ---

def test_action_outside_space_is_rejected_with_outcome():
    st = _state(_task(), [_item("lp1", "AF-500", pinned=True), _item("lp2", "AF-700")], pinned="lp1")
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    dec, out = validate_dialogue_action(
        space,
        ProposedAction(type="ask_seller", live_product_id="lp2", attributes=["capacity_liter"], intent="ask"),
        st,
        now=T0,
    )
    assert dec.action == "WAIT"
    assert out is not None and out["code"] == "NOT_IN_SPACE" and out["source"] == "validator"


def test_blocked_action_is_rejected_with_the_blocking_outcome():
    qs = [Question(question_id="q1", live_product_id="lp1", attribute="warranty_months", text="?", asked_at=T0 - timedelta(seconds=10), status="timeout")]
    st = _state(_task(), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", questions=qs)
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    dec, out = validate_dialogue_action(
        space,
        ProposedAction(type="ask_seller", live_product_id="lp1", attributes=["capacity_liter"], intent="ask"),
        st,
        now=T0,
    )
    assert dec.action == "WAIT"
    assert out is not None and out["code"] == "COOLDOWN" and out["retry"] == "transient"


def test_attributes_outside_askable_are_rejected():
    st = _state(_task(specs=[{"key": "capacity_liter", "op": ">=", "value": 5}]), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    dec, out = validate_dialogue_action(
        space,
        ProposedAction(type="ask_seller", live_product_id="lp1", attributes=["power_w"], intent="ask"),
        st,
        now=T0,
    )
    assert dec.action == "WAIT"
    assert out is not None and out["code"] == "NOT_IN_SPACE"


def test_more_than_two_attributes_rejected():
    specs = [
        {"key": "capacity_liter", "op": ">=", "value": 5},
        {"key": "warranty_months", "op": ">=", "value": 12},
        {"key": "power_w", "op": ">=", "value": 1200},
    ]
    st = _state(_task(specs=specs), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    dec, out = validate_dialogue_action(
        space,
        ProposedAction(type="ask_seller", live_product_id="lp1", attributes=["capacity_liter", "warranty_months", "power_w"], intent="ask"),
        st,
        now=T0,
    )
    assert dec.action == "WAIT"
    assert out is not None and out["code"] == "PARAM_OUT_OF_RANGE"


def test_wait_is_clamped_to_60():
    st = _state(_task(), [_item("lp1", "AF-500", pinned=True)], pinned="lp1")
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    dec, out = validate_dialogue_action(space, ProposedAction(type="wait", wait_s=999, reason="chờ"), st, now=T0)
    assert out is None
    assert dec.action == "WAIT" and dec.reason_code == "PLANNED_WAIT"
    assert dec.data["wait_s"] == 60


@pytest.mark.parametrize("action_type", ["ask_seller", "ask_buyer_observation", "drop_question", "wait", "notify_buyer"])
def test_validator_never_returns_order_or_permission_decisions(action_type: str):
    obs = [{"observation_id": "obs1", "live_product_id": "lp1", "attribute": "capacity_liter", "value": 5.5, "quote": "tầm 5,5 lít", "speech_id": "s1", "observed_at": T0.isoformat()}]
    qs = [Question(question_id="q1", live_product_id="lp1", attribute="warranty_months", text="?", asked_at=T0 - timedelta(seconds=40), status="waiting")]
    st = _state(_task(interactive=True, max_questions=1), [_item("lp1", "AF-500", pinned=True)], pinned="lp1", pending_approx=obs, questions=qs)
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)

    proposed = ProposedAction(
        type=action_type,  # type: ignore[arg-type]
        live_product_id="lp1",
        attributes=["capacity_liter"] if action_type == "ask_seller" else [],
        intent="ask" if action_type == "ask_seller" else None,
        source_observation_id="obs1" if action_type == "ask_buyer_observation" else None,
        question_id="q1" if action_type == "drop_question" else None,
        wait_s=10 if action_type == "wait" else None,
        reason="test",
    )
    dec, _ = validate_dialogue_action(space, proposed, st, now=T0)
    assert dec.action not in ("PLACE_ORDER", "PROPOSE")
    assert not (dec.action == "ASK_USER" and dec.data.get("permission"))
