from datetime import UTC, datetime

from livedeal.constraints import evaluate
from livedeal.models import CartItem, Fact, Quote, ShoppingTask

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def task(specs=None, soft=None, quantity=1):
    return ShoppingTask.model_validate({
        "taskId": "t1", "liveId": "L1",
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": 1_500_000,
                 "specs": specs or [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": soft or [], "quantity": quantity, "closeMode": "confirm_first", "permissions": {},
    })


def item(name="Nồi chiên không dầu AF-500", attributes=None, stock=5):
    return CartItem(live_product_id="p1", product_id="af", name=name, attributes=attributes or {},
                    price=1_390_000, original_price=1_790_000, stock=stock, version=1)


def fact(value, source="shop_reply", status="verified", product_id="af", attribute="capacity_liter"):
    return Fact(product_id=product_id, attribute=attribute, value=value, source=source,
                evidence_event_id="e1", observed_at=NOW, status=status)


def quote(total):
    return Quote(subtotal=total, discount=0, shipping_fee=0, total=total, price_version="p1:1", expires_at=NOW)


def test_capacity_from_shop_fact_pass():
    result = evaluate(task(), item(), [fact(5.5)], None)
    assert result.specs == {"capacity_liter": "PASS"} and result.missing == []
    assert (result.category, result.stock, result.budget) == ("PASS", "PASS", "UNKNOWN")


def test_capacity_missing_is_unknown():
    result = evaluate(task(), item(), [fact(5.5, product_id="another")], None)
    assert result.specs["capacity_liter"] == "UNKNOWN" and result.missing == ["capacity_liter"]


def test_observed_only_is_unknown():
    facts = [fact(5.5, status="observed"), fact(6, source="viewer"), fact(7, source="transcript")]
    assert evaluate(task(), item(), facts, None).specs["capacity_liter"] == "UNKNOWN"


def test_cart_attribute_counts_as_verified_and_accepts_a_comma_decimal():
    assert evaluate(task(), item(attributes={"capacity_liter": "5,5"}), [], None).specs["capacity_liter"] == "PASS"
    assert evaluate(task(), item(attributes={"capacity_liter": 4}), [], None).specs["capacity_liter"] == "FAIL"


def test_unreadable_attribute_is_unknown():
    result = evaluate(task(), item(attributes={"capacity_liter": "khá to"}), [], None)
    assert result.specs["capacity_liter"] == "UNKNOWN"


def test_conflicting_facts_unknown():
    result = evaluate(task(), item(attributes={"capacity_liter": 4}), [fact(5.5)], None)
    assert result.specs["capacity_liter"] == "UNKNOWN"
    assert "CONFLICT:capacity_liter" in result.reasons


def test_stale_fact_does_not_conflict():
    result = evaluate(task(), item(), [fact(4, status="stale"), fact(5.5)], None)
    assert result.specs["capacity_liter"] == "PASS"


def test_wrong_category_fail():
    result = evaluate(task(), item(name="Ấm siêu tốc K1"), [], None)
    assert result.category == "FAIL" and "WRONG_CATEGORY" in result.reasons


def test_category_attribute_or_name_without_accents_passes():
    by_attribute = item(name="AF-500", attributes={"category": "Nồi chiên không dầu"})
    assert evaluate(task(), by_attribute, [], None).category == "PASS"
    assert evaluate(task(), item(name="NOI CHIEN KHONG DAU af500"), [], None).category == "PASS"


def test_budget_equal_is_pass():
    assert evaluate(task(), item(), [fact(5.5)], quote(1_500_000)).budget == "PASS"


def test_budget_over_fail():
    result = evaluate(task(), item(), [fact(5.5)], quote(1_500_001))
    assert result.budget == "FAIL" and "OVER_BUDGET" in result.reasons


def test_out_of_stock_fail():
    result = evaluate(task(quantity=2), item(stock=1), [], None)
    assert result.stock == "FAIL" and "OUT_OF_STOCK" in result.reasons


def test_two_constraints_on_one_key_keep_the_worst_verdict():
    specs = [{"key": "capacity_liter", "op": "<=", "value": 5}, {"key": "capacity_liter", "op": ">=", "value": 3}]
    assert evaluate(task(specs=specs), item(), [fact(5.5)], None).specs["capacity_liter"] == "FAIL"


def test_string_specs_and_soft_preferences():
    specs = [{"key": "color", "op": "in", "value": ["Đen", "Trắng"]}]
    soft = [{"key": "warranty_months", "op": ">=", "value": 12}, {"key": "power_w", "op": ">=", "value": 1000}]
    facts = [fact("den", attribute="color"), fact(12, attribute="warranty_months")]
    result = evaluate(task(specs=specs, soft=soft), item(), facts, None)
    assert result.specs == {"color": "PASS"} and result.soft_met == 1


def test_numbers_that_look_like_thousands_or_infinity_are_unknown():
    specs = [{"key": "power_w", "op": "<=", "value": 800}]
    for raw in ("1.500", "1,000", "2.000.000", "inf", "nan"):
        result = evaluate(task(specs=specs), item(attributes={"power_w": raw}), [], None)
        assert result.specs["power_w"] == "UNKNOWN", raw


def test_accessory_named_after_the_product_is_the_wrong_category():
    for name in ("Giấy lót nồi chiên không dầu", "Nắp thay thế cho nồi chiên không dầu"):
        assert evaluate(task(), item(name=name), [], None).category == "FAIL", name
    assert evaluate(task(), item(name="Nồi AF-500 chiên không dầu 5L"), [], None).category == "PASS"
