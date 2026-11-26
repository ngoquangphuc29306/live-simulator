import pytest
from pydantic import ValidationError

from livedeal.models import Event, ShoppingTask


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
    limits = task.limits
    assert (limits.max_questions, limits.question_cooldown_s, limits.reply_timeout_s,
            limits.confirm_timeout_s, limits.max_llm_calls) == (3, 30, 60, 300, 40)


def test_task_rejects_quantity_zero():
    with pytest.raises(ValidationError):
        ShoppingTask.model_validate(task_data(quantity=0))


def test_task_rejects_float_money():
    data = task_data()
    data["hard"]["maxTotalVnd"] = 1.5
    with pytest.raises(ValidationError):
        ShoppingTask.model_validate(data)


def test_event_parses_spec_envelope():
    event = Event.model_validate({
        "schemaVersion": "1",
        "eventId": "evt_01J",
        "seq": 42,
        "liveId": "live-1",
        "type": "LIVE_PRODUCT_PRICE_CHANGED",
        "occurredAt": "2026-12-01T10:15:03Z",
        "entityVersion": 3,
        "payload": {"liveProductId": "p1", "oldPrice": 1590000, "newPrice": 1390000},
    })
    assert event.seq == 42 and event.entity_version == 3
    assert event.payload["newPrice"] == 1390000
