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
