from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from livedeal.models import (
    CartItem,
    Event,
    Fact,
    Live,
    Order,
    Quote,
    QuoteLine,
    ShoppingTask,
    Snapshot,
    SpecConstraint,
    Voucher,
)


def task_data(**override):
    data = {
        "taskId": "task_1",
        "liveId": "3f2a",
        "shopId": "9b1c",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {
            "maxTotalVnd": 1500000,
            "operator": "lte",
            "includeShipping": True,
            "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}],
        },
        "soft": [{"key": "warranty_months", "op": ">=", "value": 12}],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True, "claimVoucher": True},
    }
    data.update(override)
    return data


def test_task_parses_spec_json_with_default_limits():
    task = ShoppingTask.model_validate(task_data())
    assert task.hard.max_total_vnd == 1_500_000
    assert task.close_mode == "confirm_first"
    assert task.deadline_at is None
    limits = task.limits
    assert (limits.max_questions, limits.question_cooldown_s, limits.reply_timeout_s,
            limits.confirm_timeout_s, limits.max_llm_calls, limits.max_listen_minutes) == (3, 30, 60, 300, 40, 60)


def test_task_parses_deadline_at():
    task = ShoppingTask.model_validate(task_data(deadlineAt="2026-11-27T11:00:00Z"))
    assert task.deadline_at == datetime(2026, 11, 27, 11, 0, 0, tzinfo=UTC)


def test_task_rejects_quantity_zero():
    with pytest.raises(ValidationError):
        ShoppingTask.model_validate(task_data(quantity=0))


def test_task_rejects_float_money():
    data = task_data()
    data["hard"]["maxTotalVnd"] = 1.5
    with pytest.raises(ValidationError):
        ShoppingTask.model_validate(data)


def test_spec_constraint_supports_strict_operators_and_has_no_weight():
    assert "weight" not in SpecConstraint.model_fields
    lt = SpecConstraint(key="weight_kg", op="<", value=2)
    gt = SpecConstraint(key="capacity_liter", op=">", value=5)
    assert (lt.op, gt.op) == ("<", ">")


def test_event_parses_live_and_grant_envelopes():
    live_event = Event.model_validate({
        "schemaVersion": "1",
        "eventId": "live-1:e7f3a1:42",
        "seq": 42,
        "cursor": "e7f3a1:42",
        "liveId": "live-1",
        "type": "LIVE_PRODUCT_CHANGED",
        "occurredAt": "2026-12-01T10:15:03Z",
        "entityVersion": 3,
        "payload": {"changed": ["price"]},
    })
    assert live_event.seq == 42 and live_event.cursor == "e7f3a1:42" and live_event.entity_version == 3

    grant_event = Event.model_validate({
        "schemaVersion": "1",
        "eventId": "grant:5a8e0c3b-2d41-4f6a-9b7c-1e2f3a4b5c6d",
        "seq": None,
        "cursor": None,
        "liveId": "live-1",
        "type": "GRANT_REVOKED",
        "occurredAt": "2026-12-01T10:15:03Z",
        "entityVersion": None,
        "payload": {"grantId": "g1"},
    })
    assert grant_event.seq is None and grant_event.cursor is None


def test_fact_uses_live_product_id_and_updated_sources():
    assert "live_product_id" in Fact.model_fields
    assert "product_id" not in Fact.model_fields
    f = Fact(
        live_product_id="lp1",
        attribute="capacity_liter",
        value=5.5,
        source="seller_speech",
        evidence_event_id="s_1",
        evidence_text="năm phẩy năm lít",
        observed_at=datetime(2026, 11, 27, tzinfo=UTC),
        status="verified",
    )
    assert f.live_product_id == "lp1"
    with pytest.raises(ValidationError):
        Fact(
            live_product_id="lp1",
            attribute="capacity_liter",
            value=5.5,
            source="viewer",
            evidence_event_id="e1",
            observed_at=datetime(2026, 11, 27, tzinfo=UTC),
            status="observed",
        )


def test_quote_has_lines_and_no_price_version():
    assert "price_version" not in Quote.model_fields
    q = Quote.model_validate({
        "subtotal": 1590000,
        "discount": 200000,
        "shippingFee": 20000,
        "total": 1410000,
        "voucherApplied": "LIVE200K",
        "reasons": [],
        "expiresAt": "2026-11-27T09:20:40Z",
        "lines": [{"liveProductId": "lp1", "unitPrice": 1590000, "quantity": 1, "stock": 5, "version": 4}],
    })
    assert len(q.lines) == 1 and isinstance(q.lines[0], QuoteLine)


def test_contract_schema_models_parse():
    snap = Snapshot.model_validate({
        "cursor": "e7f3a1:3",
        "live": {
            "liveId": "L1", "shopId": "S1", "shopName": "Shop", "title": "Live",
            "status": "live", "startedAt": "2026-11-27T09:00:00Z", "endedAt": None,
        },
        "items": [{
            "liveProductId": "lp1", "productId": "p1", "variantId": None, "name": "AF-500",
            "category": "noi_chien_khong_dau", "attributes": {}, "price": 1590000,
            "originalPrice": 1790000, "stock": 5, "isPinned": True, "version": 1,
        }],
        "vouchers": [{
            "voucherId": "v1", "code": "SHOP5", "type": "Percentage", "value": 5,
            "maxValue": 50000, "minOrderAmount": 0, "startsAt": "2026-11-01T00:00:00Z",
            "endsAt": "2026-12-31T16:59:59Z", "remaining": 100, "livestreamId": None,
            "targetAccountId": None, "inWallet": False,
        }],
    })
    assert isinstance(snap.live, Live) and isinstance(snap.items[0], CartItem) and isinstance(snap.vouchers[0], Voucher)
    order = Order.model_validate({
        "orderId": "o1", "orderCode": "SC-1", "operationId": "order:t1:1",
        "status": "Pending", "total": 1410000, "createdAt": "2026-11-27T09:17:30Z",
    })
    assert order.order_code == "SC-1" and order.operation_id == "order:t1:1"


def test_question_deadline_defaults_to_reply_timeout():
    from datetime import timedelta
    from livedeal.models import Question

    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    q = Question(question_id="q1", live_product_id="lp1", attribute="capacity_liter", text="?", asked_at=t0)
    assert q.deadline(60) == t0 + timedelta(seconds=60)

    ext = q.model_copy(update={"reply_deadline": t0 + timedelta(seconds=90), "extended": True})
    assert ext.deadline(60) == t0 + timedelta(seconds=90)


def test_new_state_contains_no_unregistered_classes(recwarn):
    from datetime import timedelta
    from livedeal.graph import initial_state, make_serde
    from livedeal.models import Question

    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    task = ShoppingTask.model_validate(task_data())
    st = initial_state(task)
    st["questions"] = [
        Question(
            question_id="q1",
            live_product_id="lp1",
            attribute="capacity_liter",
            text="Shop ơi mấy lít?",
            asked_at=t0,
            kind="clarify",
            source_observation_id="obs_1",
            reply_deadline=t0 + timedelta(seconds=90),
            extended=True,
        )
    ]
    st["speech_log"] = [{"speech_id": "s1", "epoch": "ep1", "seq": 1, "text": "5 lít", "gap": False}]
    st["blocked_actions"] = {"ask_seller:lp1:capacity_liter": {"code": "COOLDOWN", "retry": "transient"}}
    st["last_outcomes"] = [{"action_key": "ask_seller:lp1:capacity_liter", "status": "rejected"}]
    st["llm_budget"] = {"tokens": 25.0, "capacity": 30, "refill_per_min": 4.0, "reserve_p0": 10}

    serde = make_serde()
    blob = serde.dumps_typed(st)
    loaded = serde.loads_typed(blob)
    assert loaded["speech_log"] == st["speech_log"]
    assert loaded["blocked_actions"] == st["blocked_actions"]
    assert loaded["questions"][0].kind == "clarify"
    assert not any("msgpack" in str(w.message).lower() for w in recwarn.list)


def test_new_state_is_readable_by_old_question_model(monkeypatch):
    from datetime import timedelta
    from typing import Literal
    from pydantic import Field
    import livedeal.models as models_mod
    from livedeal.graph import make_serde
    from livedeal.models import Question, Wire

    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    new_q = Question(
        question_id="q1",
        live_product_id="lp1",
        attribute="capacity_liter",
        attributes=["capacity_liter"],
        text="Shop ơi mấy lít?",
        asked_at=t0,
        status="waiting",
        kind="clarify",
        source_observation_id="obs_1",
        reply_deadline=t0 + timedelta(seconds=90),
        extended=True,
    )
    serde = make_serde()
    blob = serde.dumps_typed(new_q)

    class OldQuestion(Wire):
        question_id: str
        live_product_id: str
        attribute: str
        attributes: list[str] = Field(default_factory=list)
        text: str
        comment_id: str | None = None
        asked_at: datetime
        status: Literal["waiting", "answered", "timeout"] = "waiting"

    monkeypatch.setattr(models_mod, "Question", OldQuestion)
    loaded = make_serde().loads_typed(blob)
    assert isinstance(loaded, OldQuestion)
    assert loaded.question_id == "q1"
    assert loaded.attribute == "capacity_liter"
    assert not hasattr(loaded, "kind")


async def test_old_checkpoint_without_new_fields_resumes():
    from langgraph.checkpoint.memory import MemorySaver
    from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
    from livedeal.models import InboxItem
    from tests.fakes import FakePlatform

    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)
    fp = FakePlatform(now=lambda: t0)
    task = ShoppingTask.model_validate(task_data(liveId=fp.live.live_id))
    # Build an old-style state dict stripped of all new Phase 1/2 fields
    old_state = initial_state(task)
    for new_key in (
        "speech_log", "speech_applied", "seen_speech", "blocked_actions", "last_outcomes",
        "plan_signature", "replan_pending", "llm_budget", "shadow_budget", "gate_since",
        "gated_confirm", "next_dialogue_at", "proposed_action", "replans_this_turn", "turn_llm_calls",
    ):
        old_state.pop(new_key, None)

    serde = make_serde()
    restored_state = serde.loads_typed(serde.dumps_typed(old_state))
    graph = build_graph(GraphDeps(client=fp, now=lambda: t0), checkpointer=MemorySaver(serde=serde))
    cfg = {"configurable": {"thread_id": task.task_id}}
    snap = await fp.get_snapshot(fp.live.live_id)
    out = await graph.ainvoke({**restored_state, "item": InboxItem(kind="snapshot", payload=snap, received_at=t0)}, cfg)
    assert out["sse_cursor"] == snap.cursor
