import pytest

from livedeal.llm import clean_price_artifacts, extract_money_amounts_vnd, parse_price_bounds, parse_request_flexible, price_limits
from livedeal.models import SpecConstraint


@pytest.mark.parametrize(("text", "expected"), [
    ("2 bình, mỗi chiếc dưới 1tr25, tổng không quá 2.500.000đ", (2_500_000, 1_249_999)),
    ("ngân sách 1 triệu 50 nghìn", (1_050_000, None)),
    ("giá <= 790.000", (790_000, None)),
    ("đơn giá 790k trở xuống", (None, 790_000)),
    ("2 hộp, dưới 375k/hộp", (None, 374_999)),
    ("máy 4K, RAM 16GB, giá nhỏ hơn 2 triệu rưỡi", (2_499_999, None)),
    ("ngân sách không vượt 1,05 triệu", (1_050_000, None)),
    ("gối dưới 430k, voucher giảm 50k", (429_999, None)),
    ("nâng ngân sách lên 230k", (230_000, None)),
    ("đổi ngân sách thành 200k", (200_000, None)),
    ("giá 150k", (150_000, None)),
    ("<150000 VND", (149_999, None)),
])
def test_upper_bounds(text, expected):
    assert price_limits(text) == expected


@pytest.mark.parametrize("text", [
    "2kg, 4kW, TV 4K, mẫu AX800K", "phí ship dưới 30k", "voucher tối đa 80k",
    "từ 300k đến 600k", "300–600k", "khoảng 600k", "không dưới 350k",
    "giá > 700.000", "giá < 4 kg", "dưới 1.250 triệu", "dưới 1,2,3 triệu",
    "bộ ly giá cũ 420k", "giá dưới 0đ", "ngân sách dưới 1đ",
])
def test_no_unsafe_model_fallback(text):
    assert price_limits(text, 900_000) == (None, None)


@pytest.mark.parametrize("text", ["dưới 150", "ngân sách < 80 USD", "giá dưới 2 triệu USD", "giá dưới ba trăm",
                                  "từ 150k đến 230k", "giá <= 100", "máy giá dưới 1m75"])
def test_uncertain_amount_or_range_requires_clarification(text):
    parsed = parse_price_bounds(text)
    assert parsed.total is None and parsed.unit is None and parsed.needs_clarification


@pytest.mark.parametrize(("text", "cap"), [
    ("nâng ngân sách từ 150k lên 230k", 230_000),
    ("đổi ngân sách từ 350 nghìn thành dưới 300k", 299_999),
    ("hạ trần tổng từ 1,4 triệu xuống 1tr2", 1_200_000),
])
def test_explicit_budget_edit_supersedes_previous_amount(text, cap):
    parsed = parse_price_bounds(text)
    assert parsed.total == cap and not parsed.needs_clarification


def test_money_mentions_preserve_order_and_model_codes():
    assert extract_money_amounts_vnd("AX800K, TV 4K, giá từ 840k tới 1tr3.") == [840_000, 1_300_000]


async def test_fallback_reports_ambiguous_money_and_preserves_nominal_budget():
    draft = await parse_request_flexible(None, "giá khoảng 550k")
    assert draft.max_total_vnd is None and draft.unresolved_requirements
    draft = await parse_request_flexible(None, "dưới 650k")
    assert draft.max_total_vnd == 650_000
    assert price_limits("dưới 650k", draft.max_total_vnd) == (649_999, None)


def test_artifacts_removed_only_when_whole_condition_is_enforced():
    specs = [SpecConstraint(key="unit_price_vnd", op="<", value=600_000),
             SpecConstraint(key="unit_price_vnd", op=">=", value=300_000)]
    notes = ["giá mỗi chiếc < 600k", "giá mỗi chiếc < 600k và chống nước", "giá tổng <= 700000"]
    specs, notes, unresolved = clean_price_artifacts(specs, notes, ["unit_price_vnd"], 1_000_000, 599_999)
    assert [s.op for s in specs] == [">="]
    assert notes == ["giá mỗi chiếc < 600k và chống nước", "giá tổng <= 700000"]
    assert unresolved == ["unit_price_vnd"]
