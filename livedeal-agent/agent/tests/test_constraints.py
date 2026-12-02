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


def item(name="Nồi chiên không dầu AF-500", attributes=None, stock=5, live_product_id="p1",
         product_id="af", variant_id=None, category=None):
    return CartItem(live_product_id=live_product_id, product_id=product_id, variant_id=variant_id,
                    name=name, category=category, attributes=attributes or {},
                    price=1_390_000, original_price=1_790_000, stock=stock, version=1)


def fact(value, source="seller_speech", status="verified", live_product_id="p1", attribute="capacity_liter"):
    return Fact(live_product_id=live_product_id, attribute=attribute, value=value, source=source,
                evidence_event_id="e1", observed_at=NOW, status=status)


def quote(total):
    return Quote(subtotal=total, discount=0, shipping_fee=0, total=total, expires_at=NOW, lines=[])


def test_capacity_from_shop_fact_pass():
    result = evaluate(task(), item(), [fact(5.5)], None)
    assert result.specs == {"capacity_liter": "PASS"} and result.missing == []
    assert (result.category, result.stock, result.budget) == ("PASS", "PASS", "UNKNOWN")


def test_capacity_missing_is_unknown():
    result = evaluate(task(), item(), [fact(5.5, live_product_id="another")], None)
    assert result.specs["capacity_liter"] == "UNKNOWN" and result.missing == ["capacity_liter"]


def test_observed_only_is_unknown():
    facts = [fact(5.5, status="observed"), fact(6, source="description", status="verified")]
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


def test_category_field_wins_over_name():
    matches_by_field = item(name="AF-500", category="noi_chien_khong_dau")
    assert evaluate(task(), matches_by_field, [], None).category == "PASS"

    mismatch_by_field = item(name="Nồi chiên không dầu mini", category="phu_kien")
    assert evaluate(task(), mismatch_by_field, [], None).category == "FAIL"

    field_beats_attr = item(name="AF-500", category="am_sieu_toc", attributes={"category": "noi_chien_khong_dau"})
    assert evaluate(task(), field_beats_attr, [], None).category == "FAIL"


def test_variant_facts_do_not_leak():
    specs = [{"key": "color", "op": "==", "value": "Đen"}]
    black = item(name="Nồi chiên không dầu AF-500 - Đen", live_product_id="lp-black", product_id="af", variant_id="v-black")
    white = item(name="Nồi chiên không dầu AF-500 - Trắng", live_product_id="lp-white", product_id="af", variant_id="v-white")
    facts = [fact("Đen", live_product_id="lp-black", attribute="color")]
    assert evaluate(task(specs=specs), black, facts, None).specs["color"] == "PASS"
    assert evaluate(task(specs=specs), white, facts, None).specs["color"] == "UNKNOWN"


def test_strict_less_than():
    specs = [{"key": "weight_kg", "op": "<", "value": 2}]
    assert evaluate(task(specs=specs), item(), [fact(2, attribute="weight_kg")], None).specs["weight_kg"] == "FAIL"
    assert evaluate(task(specs=specs), item(), [fact(1.9, attribute="weight_kg")], None).specs["weight_kg"] == "PASS"

    gt_specs = [{"key": "capacity_liter", "op": ">", "value": 5}]
    assert evaluate(task(specs=gt_specs), item(), [fact(5)], None).specs["capacity_liter"] == "FAIL"
    assert evaluate(task(specs=gt_specs), item(), [fact(5.1)], None).specs["capacity_liter"] == "PASS"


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


def test_uncategorized_falls_back_to_name_and_matches_quick_demo_products():
    # DemoController creates products without categoryId, so ProductService returns "Uncategorized".
    assert evaluate(task(), item(name="Nồi chiên không dầu AF-500", category="Uncategorized"), [], None).category == "PASS"
    assert evaluate(task(), item(name="Nồi chiên AF-700", category="Uncategorized"), [], None).category == "PASS"
    assert evaluate(task(), item(name="Ấm siêu tốc K1", category="Uncategorized"), [], None).category == "FAIL"
    assert evaluate(task(), item(name="Nồi cơm điện C1", category="Uncategorized"), [], None).category == "FAIL"
    assert evaluate(task(), item(name="Giấy lót nồi chiên không dầu", category="Uncategorized"), [], None).category == "FAIL"

    # If the user asked for a specific model in query, do not match a different model via core phrase.
    specific_task = task().model_copy(
        update={"product": task().product.model_copy(update={"query": "nồi chiên AF-500"})}
    )
    assert evaluate(specific_task, item(name="Nồi chiên AF-500", category="Uncategorized"), [], None).category == "PASS"
    assert evaluate(specific_task, item(name="Nồi chiên AF-700", category="Uncategorized"), [], None).category == "FAIL"


def test_p1_2_dynamic_category_name_fallback_preserves_buyer_subtype_requirements():
    """Exact P1.2 repro & dynamic category subtype preservation when catalog category is missing."""
    washer_task = ShoppingTask.model_validate({
        "taskId": "t_washer",
        "liveId": "L1",
        "product": {"query": "máy giặt cửa trước", "category": "may_giat_cua_truoc"},
        "hard": {"maxTotalVnd": 12_000_000, "specs": []},
        "soft": [],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {},
    })

    # Required P1.2 acceptance cases (missing both item.category and item.attributes["category"])
    assert evaluate(washer_task, item(name="Máy giặt cửa trên", category=None, attributes={}), [], None).category == "FAIL"
    assert evaluate(washer_task, item(name="Máy giặt cửa trước", category=None, attributes={}), [], None).category == "PASS"
    assert evaluate(washer_task, item(name="Máy giặt", category=None, attributes={}), [], None).category == "FAIL"
    assert evaluate(washer_task, item(name="Máy giặt LG FV1409", category=None, attributes={}), [], None).category == "FAIL"
    assert evaluate(washer_task, item(name="Máy giặt cửa trước LG 9kg", category=None, attributes={}), [], None).category == "PASS"

    # When catalog category IS provided, catalog category match still governs cleanly
    assert evaluate(washer_task, item(name="LG FV1409", category="may_giat_cua_truoc"), [], None).category == "PASS"
    assert evaluate(washer_task, item(name="Máy giặt cửa trước LG", category="may_giat_cua_tren"), [], None).category == "FAIL"

    # Same protection works for arbitrary dynamic categories (no washing-machine special casing)
    ac_task = washer_task.model_copy(
        update={"product": washer_task.product.model_copy(update={"query": "điều hòa 2 chiều", "category": "dieu_hoa_2_chieu"})}
    )
    assert evaluate(ac_task, item(name="Điều hòa 1 chiều Panasonic"), [], None).category == "FAIL"
    assert evaluate(ac_task, item(name="Điều hòa Panasonic"), [], None).category == "FAIL"
    assert evaluate(ac_task, item(name="Điều hòa 2 chiều Panasonic"), [], None).category == "PASS"

    # Open-category search (category="") must also keep all buyer subtype requirements
    open_washer = washer_task.model_copy(
        update={"product": washer_task.product.model_copy(update={"category": ""})}
    )
    assert evaluate(open_washer, item(name="Máy giặt cửa trên"), [], None).category == "FAIL"
    assert evaluate(open_washer, item(name="Máy giặt"), [], None).category == "FAIL"
    assert evaluate(open_washer, item(name="Máy giặt cửa trước LG 9kg"), [], None).category == "PASS"

    # Shortened air-fryer alias must still reject contradictory trailing modifiers like "ngập dầu"
    assert evaluate(task(), item(name="Nồi chiên ngập dầu AF-700", category="Uncategorized"), [], None).category == "FAIL"
