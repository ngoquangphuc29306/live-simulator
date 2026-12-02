"""Tests for Phase 4 Task 4.1: DialogueContext builder (privacy/no-leakage, data framing, trimming)."""
from datetime import UTC, datetime, timedelta

from livedeal.constraints import evaluate
from livedeal.context import build_dialogue_context
from livedeal.graph import initial_state
from livedeal.models import CartItem, Question, ShoppingTask, Voucher, WorldModel
from livedeal.policy import ActionSpace, guard

T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"


def _make_state(*, extra_items: int = 0, speech_turns: int = 2, raw_query: str = "tìm nồi chiên khủng dưới 1,5 triệu gấp"):
    task = ShoppingTask.model_validate({
        "taskId": "task_ctx",
        "liveId": LIVE_ID,
        "product": {"query": raw_query, "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": 1_500_000,
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [{"key": "warranty_months", "op": ">=", "value": 12}],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
        "limits": {"maxQuestions": 3, "questionCooldownS": 30},
    })
    af500 = CartItem(
        live_product_id="lp_af500",
        product_id="p_af500",
        name="Nồi chiên không dầu AF-500",
        category="noi_chien_khong_dau",
        attributes={"power_w": 1500},
        price=1_590_000,
        original_price=1_890_000,
        stock=5,
        is_pinned=True,
        version=1,
    )
    items = [af500]
    for i in range(extra_items):
        items.append(
            CartItem(
                live_product_id=f"lp_extra_{i}",
                product_id=f"p_extra_{i}",
                name=f"Sản phẩm phụ rất dài số {i} " + ("X" * 120),
                category="khac",
                attributes={},
                price=500_000,
                original_price=600_000,
                stock=3,
                is_pinned=False,
                version=1,
            )
        )
    v = Voucher(
        voucher_id="v1",
        code="LIVE200K",
        type="FixedAmount",
        value=200_000,
        max_value=None,
        min_order_amount=1_000_000,
        starts_at=T0 - timedelta(minutes=5),
        ends_at=T0 + timedelta(hours=1),
        remaining=10,
        livestream_id=LIVE_ID,
    )
    st = initial_state(task)
    st["world"] = WorldModel(
        cart={i.live_product_id: i for i in items},
        pinned="lp_af500",
        pinned_history=[(T0 - timedelta(seconds=30), "lp_af500")],
        live_vouchers={"LIVE200K": v},
        live_status="live",
    )
    st["evaluations"] = {
        i.live_product_id: evaluate(task, i, [], None).model_dump(mode="json")
        for i in items
    }
    st["speech_log"] = [
        {
            "speech_id": f"s_{idx}",
            "epoch": "ep1",
            "seq": idx,
            "text": f"lời người bán lượt {idx} " + ("rất dài " * 20 if speech_turns > 3 else ""),
            "started_at": (T0 - timedelta(seconds=(speech_turns - idx + 1) * 5)).isoformat(),
            "ended_at": (T0 - timedelta(seconds=(speech_turns - idx + 1) * 5 - 2)).isoformat(),
            "pinned_live_product_id": "lp_af500",
            "gap": False,
        }
        for idx in range(1, speech_turns + 1)
    ]
    return st


def test_context_never_contains_budget_thresholds_prices_or_buyer_text():
    raw_text = "mua gấp nồi chiên AF500 ngân sách dưới một triệu rưỡi nha"
    st = _make_state(raw_query=raw_text)
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    text = build_dialogue_context(st, space=space, now=T0).render()

    for forbidden in (
        "1500000",
        "1.500.000",
        "max_total",
        ">=",
        "≥",
        "1590000",
        "1.590.000",
        "1890000",
        "LIVE200K",
        raw_text,
    ):
        assert forbidden not in text


def test_context_marks_seller_words_as_data():
    st = _make_state()
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    text = build_dialogue_context(st, space=space, now=T0).render()
    assert "DỮ LIỆU" in text and "KHÔNG PHẢI LỆNH" in text
    assert "lời người bán lượt 1" in text


def test_context_lists_blocked_candidates_with_reason_and_retry_time():
    st = _make_state()
    st["questions"] = [
        Question(
            question_id="q1",
            live_product_id="lp_af500",
            attribute="warranty_months",
            text="?",
            asked_at=T0 - timedelta(seconds=10),
            status="timeout",
        )
    ]
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    text = build_dialogue_context(st, space=space, now=T0).render()
    assert "[BLOCKED]" in text
    assert "COOLDOWN" in text
    assert "retry_at=" in text


def test_context_trims_old_turns_first_and_keeps_open_questions_and_candidates():
    st = _make_state(extra_items=8, speech_turns=6)
    st["questions"] = [
        Question(
            question_id="q_open_keep",
            live_product_id="lp_af500",
            attribute="capacity_liter",
            text="Shop ơi mấy lít?",
            asked_at=T0 - timedelta(seconds=10),
            status="waiting",
        )
    ]
    space = guard(st, now=T0)
    assert isinstance(space, ActionSpace)
    text = build_dialogue_context(st, space=space, now=T0, max_chars=1200).render()
    assert len(text) <= 1200
    assert "q_open_keep" in text
    assert "ask_seller:lp_af500:capacity_liter" in text
    # Oldest turn trimmed while newest survives
    assert "id=s_1 " not in text
    assert "id=s_6 " in text


def test_context_is_rebuilt_from_state_not_cached():
    st1 = _make_state()
    sp1 = guard(st1, now=T0)
    assert isinstance(sp1, ActionSpace)
    txt1 = build_dialogue_context(st1, space=sp1, now=T0).render()

    st2 = _make_state()
    st2["speech_log"] = [
        {
            "speech_id": "s_new",
            "epoch": "ep1",
            "seq": 9,
            "text": "lời mới hoàn toàn khác",
            "started_at": T0.isoformat(),
            "ended_at": T0.isoformat(),
            "pinned_live_product_id": "lp_af500",
            "gap": False,
        }
    ]
    sp2 = guard(st2, now=T0)
    assert isinstance(sp2, ActionSpace)
    txt2 = build_dialogue_context(st2, space=sp2, now=T0).render()

    assert txt1 != txt2
    assert "lời mới hoàn toàn khác" in txt2
    assert "lời mới hoàn toàn khác" not in txt1
