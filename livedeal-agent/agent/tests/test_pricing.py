from datetime import UTC, datetime, timedelta

from livedeal.constraints import Evaluation, evaluate
from livedeal.models import CartItem, Offer, Quote, QuoteLine, ShoppingTask, Voucher
from livedeal.pricing import choose_best_offers, drop_voucher, quote_cache_key, rank_candidates
from tests.fakes import FakePlatform

T0 = datetime(2026, 11, 27, 9, 15, 40, tzinfo=UTC)
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
AF500_ID = "a1000000-0000-4000-8000-000000000002"
AF700_ID = "a1000000-0000-4000-8000-000000000004"


def make_task(max_total: int = 1_500_000) -> ShoppingTask:
    return ShoppingTask.model_validate({
        "taskId": "task_b3",
        "liveId": LIVE_ID,
        "product": {"query": "nồi chiên không dầu", "category": "noi_chien_khong_dau"},
        "hard": {"maxTotalVnd": max_total, "specs": [{"key": "capacity_liter", "op": ">=", "value": 5}]},
        "soft": [{"key": "warranty_months", "op": ">=", "value": 12}],
        "quantity": 1,
        "closeMode": "confirm_first",
        "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True},
    })


def make_voucher(
    code: str,
    *,
    vtype: str = "FixedAmount",
    value: int = 100_000,
    max_value: int | None = None,
    min_order: int = 0,
    remaining: int = 10,
    ends_in_min: int = 30,
    livestream_id: str | None = LIVE_ID,
) -> Voucher:
    return Voucher(
        voucher_id=f"d1000000-0000-4000-8000-{abs(hash(code)) % 10**12:012d}",
        code=code,
        type=vtype,
        value=value,
        max_value=max_value,
        min_order_amount=min_order,
        starts_at=T0 - timedelta(minutes=10),
        ends_at=T0 + timedelta(minutes=ends_in_min),
        remaining=remaining,
        livestream_id=livestream_id,
    )


async def test_picks_lowest_total():
    fp = FakePlatform(now=lambda: T0)
    v_live = make_voucher("LIVE200K", value=200_000, min_order=1_000_000)
    v_shop = make_voucher("SHOP5", vtype="Percentage", value=5, max_value=50_000, livestream_id=None)
    fp.vouchers = {v_live.code: v_live, v_shop.code: v_shop}

    cache: dict = {}
    offers = await choose_best_offers(
        fp,
        make_task(),
        [fp.items[AF500_ID]],
        [v_shop, v_live],
        cache,
        T0,
    )
    assert AF500_ID in offers
    assert offers[AF500_ID].voucher_code == "LIVE200K"
    assert offers[AF500_ID].quote.total == 1_410_000


async def test_skips_invalid_voucher():
    fp = FakePlatform(now=lambda: T0)
    # Voucher appears valid in local list, but platform returns VOUCHER_INVALID:INACTIVE on quote
    ghost = make_voucher("GHOST300K", value=300_000)
    valid = make_voucher("LIVE200K", value=200_000)
    fp.vouchers = {valid.code: valid}  # GHOST300K not active on platform!

    cache: dict = {}
    offers = await choose_best_offers(
        fp,
        make_task(),
        [fp.items[AF500_ID]],
        [ghost, valid],
        cache,
        T0,
    )
    assert offers[AF500_ID].voucher_code == "LIVE200K"
    assert offers[AF500_ID].quote.total == 1_410_000


async def test_max_five_quotes_per_turn():
    fp = FakePlatform(now=lambda: T0)
    af700 = CartItem(
        live_product_id=AF700_ID,
        product_id="b1000000-0000-4000-8000-000000000004",
        variant_id=None,
        name="Nồi chiên không dầu AF-700",
        category="noi_chien_khong_dau",
        attributes={"capacity_liter": 7, "warranty_months": 24},
        price=1_890_000,
        original_price=2_190_000,
        stock=3,
        is_pinned=False,
        version=1,
    )
    fp.items[AF700_ID] = af700
    vouchers = [make_voucher(f"V{i}", value=10_000 * (i + 1)) for i in range(8)]
    fp.vouchers = {v.code: v for v in vouchers}

    cache: dict = {}
    offers = await choose_best_offers(
        fp,
        make_task(),
        [fp.items[AF500_ID], af700],
        vouchers,
        cache,
        T0,
        budget=5,
    )
    assert len(fp.quote_calls) == 5
    # First 2 calls must be baseline (no voucher) for both items
    assert fp.quote_calls[0]["voucher_code"] is None
    assert fp.quote_calls[1]["voucher_code"] is None
    # Both items must have an offer
    assert AF500_ID in offers and AF700_ID in offers


async def test_cache_hit_makes_no_call():
    fp = FakePlatform(now=lambda: T0)
    v = make_voucher("LIVE200K", value=200_000)
    fp.vouchers = {v.code: v}
    cache: dict = {}

    await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v], cache, T0)
    first_count = len(fp.quote_calls)
    assert first_count == 2  # None + LIVE200K

    offers2 = await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v], cache, T0 + timedelta(seconds=30))
    assert len(fp.quote_calls) == first_count
    assert offers2[AF500_ID].quote.total == 1_410_000


async def test_expired_cache_entry_requotes():
    fp = FakePlatform(now=lambda: T0)
    v = make_voucher("LIVE200K", value=200_000)
    fp.vouchers = {v.code: v}
    cache: dict = {}

    await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v], cache, T0)
    assert len(fp.quote_calls) == 2

    # Advance beyond quote expires_at (5 minutes)
    later = T0 + timedelta(minutes=6)
    fp._now = lambda: later
    await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v], cache, later)
    assert len(fp.quote_calls) == 4


async def test_voucher_event_drops_its_cache_entries():
    fp = FakePlatform(now=lambda: T0)
    v1 = make_voucher("LIVE200K", value=200_000)
    v2 = make_voucher("SHOP5", vtype="Percentage", value=5, max_value=50_000, livestream_id=None)
    fp.vouchers = {v1.code: v1, v2.code: v2}
    cache: dict = {}

    await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v1, v2], cache, T0)
    assert len(fp.quote_calls) == 3  # None, LIVE200K, SHOP5
    assert quote_cache_key(AF500_ID, fp.items[AF500_ID].version, "LIVE200K") in cache
    assert quote_cache_key(AF500_ID, fp.items[AF500_ID].version, "SHOP5") in cache

    drop_voucher(cache, "LIVE200K")
    assert quote_cache_key(AF500_ID, fp.items[AF500_ID].version, "LIVE200K") not in cache
    assert quote_cache_key(AF500_ID, fp.items[AF500_ID].version, "SHOP5") in cache
    assert quote_cache_key(AF500_ID, fp.items[AF500_ID].version, None) in cache

    # Re-running only re-quotes LIVE200K (1 call instead of 3)
    await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v1, v2], cache, T0 + timedelta(seconds=10))
    assert len(fp.quote_calls) == 4


async def test_tie_breaks_earlier_voucher_expiry():
    fp = FakePlatform(now=lambda: T0)
    v_later = make_voucher("LATER200", value=200_000, ends_in_min=60)
    v_sooner = make_voucher("SOONER200", value=200_000, ends_in_min=15)
    fp.vouchers = {v_later.code: v_later, v_sooner.code: v_sooner}
    cache: dict = {}

    offers = await choose_best_offers(fp, make_task(), [fp.items[AF500_ID]], [v_later, v_sooner], cache, T0)
    assert offers[AF500_ID].voucher_code == "SOONER200"


def test_rank_tie_breaks_on_soft():
    task = make_task(max_total=1_500_000)
    item_a = CartItem(
        live_product_id="lp-a",
        product_id="p-a",
        name="Nồi chiên không dầu A",
        category="noi_chien_khong_dau",
        attributes={"capacity_liter": 5.5},
        price=1_390_000,
        original_price=1_590_000,
        stock=3,
        version=1,
    )
    item_b = CartItem(
        live_product_id="lp-b",
        product_id="p-b",
        name="Nồi chiên không dầu B",
        category="noi_chien_khong_dau",
        attributes={"capacity_liter": 5.5, "warranty_months": 12},
        price=1_390_000,
        original_price=1_590_000,
        stock=3,
        version=1,
    )
    item_fail = CartItem(
        live_product_id="lp-c",
        product_id="p-c",
        name="Nồi chiên không dầu C",
        category="noi_chien_khong_dau",
        attributes={"capacity_liter": 3.0, "warranty_months": 24},
        price=900_000,
        original_price=1_000_000,
        stock=3,
        version=1,
    )

    def mk_offer(lp_id: str, total: int) -> Offer:
        return Offer(
            quote=Quote(
                subtotal=total - 20_000,
                discount=0,
                shipping_fee=20_000,
                total=total,
                voucher_applied=None,
                reasons=[],
                expires_at=T0 + timedelta(minutes=5),
                lines=[QuoteLine(live_product_id=lp_id, unit_price=total - 20_000, quantity=1, stock=3, version=1)],
            ),
            voucher_code=None,
        )

    oa = mk_offer("lp-a", 1_410_000)
    ob = mk_offer("lp-b", 1_410_000)
    oc = mk_offer("lp-c", 920_000)

    ev_a = evaluate(task, item_a, [], oa.quote)
    ev_b = evaluate(task, item_b, [], ob.quote)
    ev_c = evaluate(task, item_fail, [], oc.quote)

    ranked = rank_candidates([(item_a, ev_a, oa), (item_b, ev_b, ob), (item_fail, ev_c, oc)])
    assert [r[0].live_product_id for r in ranked] == ["lp-b", "lp-a"]
    assert ranked[0][1].soft_met == 1 and ranked[1][1].soft_met == 0
