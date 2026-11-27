"""Offer selection via platform quote API with per-turn budget, TTL cache, and deterministic ranking (spec 8.5)."""
from datetime import UTC, datetime
from typing import Any

from livedeal.constraints import Evaluation
from livedeal.models import CartItem, Offer, Quote, ShoppingTask, Voucher
from livedeal.platform_client import PlatformError


def quote_cache_key(live_product_id: str, version: int, voucher_code: str | None) -> str:
    return f"{live_product_id}|{version}|{voucher_code or ''}"


def drop_voucher(cache: dict[Any, Any], code: str) -> None:
    """Removes all cached quote entries referencing `code` (called on LIVE_VOUCHER_* events)."""
    if not code:
        return
    suffix = f"|{code}"
    to_remove = [
        k
        for k in list(cache.keys())
        if (isinstance(k, str) and k.endswith(suffix))
        or (isinstance(k, tuple) and len(k) == 3 and k[2] == code)
    ]
    for k in to_remove:
        cache.pop(k, None)


def _theoretical_discount(voucher: Voucher, subtotal: int) -> int:
    if voucher.type == "FixedAmount":
        return min(voucher.value, subtotal)
    raw = (subtotal * voucher.value) // 100
    if voucher.max_value is not None:
        raw = min(raw, voucher.max_value)
    return min(raw, subtotal)


def _eligible_vouchers(
    vouchers: list[Voucher],
    *,
    task: ShoppingTask,
    subtotal: int,
    now: datetime,
) -> list[Voucher]:
    seen_codes: set[str] = set()
    eligible: list[Voucher] = []
    for v in vouchers:
        if v.code in seen_codes:
            continue
        seen_codes.add(v.code)
        if now < v.starts_at or now > v.ends_at:
            continue
        if v.remaining <= 0:
            continue
        if v.min_order_amount > subtotal:
            continue
        if v.livestream_id is not None and v.livestream_id != task.live_id:
            continue
        eligible.append(v)

    eligible.sort(key=lambda v: (-_theoretical_discount(v, subtotal), v.ends_at, v.code))
    return eligible


def _get_cached_quote(cache: dict[Any, Any], key: str, now: datetime) -> Quote | None:
    raw = cache.get(key)
    if raw is None:
        return None
    quote = raw if isinstance(raw, Quote) else Quote.model_validate(raw)
    if now >= quote.expires_at:
        cache.pop(key, None)
        return None
    return quote


def _is_valid_voucher_quote(quote: Quote, voucher_code: str | None) -> bool:
    if voucher_code is None:
        return True
    if any(r.startswith("VOUCHER_INVALID:") for r in quote.reasons):
        return False
    return quote.voucher_applied == voucher_code


async def choose_best_offers(
    client: Any,
    task: ShoppingTask,
    items: list[CartItem],
    vouchers: list[Voucher],
    cache: dict[str, Any],
    now: datetime,
    budget: int = 5,
) -> dict[str, Offer]:
    """Selects the lowest-total valid Offer per candidate item using at most `budget` quote calls per turn.

    - Baseline (no voucher) is always attempted first for each item before testing vouchers.
    - Valid cached quotes (not expired at `now`) reuse results without spending `budget`.
    - Ties on total prefer the voucher expiring earlier (and no-voucher over a 0-discount voucher).
    """
    if not items:
        return {}

    voucher_by_code = {v.code: v for v in vouchers}
    calls_used = 0

    # Build ordered quote attempts: pass 1 = baseline (no voucher) for every item,
    # pass 2 = eligible vouchers ordered by largest theoretical discount across items.
    baseline_attempts: list[tuple[CartItem, str | None]] = [(item, None) for item in items]

    voucher_candidates: list[tuple[int, datetime, CartItem, str]] = []
    for item in items:
        subtotal = item.price * task.quantity
        for v in _eligible_vouchers(vouchers, task=task, subtotal=subtotal, now=now):
            voucher_candidates.append((-_theoretical_discount(v, subtotal), v.ends_at, item, v.code))
    voucher_candidates.sort(key=lambda t: (t[0], t[1], t[2].live_product_id, t[3]))

    ordered_attempts: list[tuple[CartItem, str | None]] = [
        *baseline_attempts,
        *((item, code) for _, _, item, code in voucher_candidates),
    ]

    offers_by_item: dict[str, list[Offer]] = {item.live_product_id: [] for item in items}

    for item, voucher_code in ordered_attempts:
        key = quote_cache_key(item.live_product_id, item.version, voucher_code)
        quote = _get_cached_quote(cache, key, now)
        if quote is None:
            if calls_used >= budget:
                continue
            try:
                quote = await client.quote(
                    task.live_id,
                    [{"liveProductId": item.live_product_id, "quantity": task.quantity}],
                    voucher_code=voucher_code,
                )
            except PlatformError as exc:
                if exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED"):
                    raise
                continue
            calls_used += 1
            cache[key] = quote

        if _is_valid_voucher_quote(quote, voucher_code):
            offers_by_item[item.live_product_id].append(Offer(quote=quote, voucher_code=voucher_code))

    best: dict[str, Offer] = {}
    far_future = datetime(9999, 12, 31, tzinfo=UTC)

    def _offer_rank(offer: Offer) -> tuple[int, int, datetime]:
        # Lowest total first; if tied, prefer not spending a voucher if discount == 0,
        # otherwise prefer voucher expiring earlier.
        if offer.voucher_code is None:
            return (offer.quote.total, 0, far_future)
        v = voucher_by_code.get(offer.voucher_code)
        ends = v.ends_at if v is not None else far_future
        waste_rank = 1 if offer.quote.discount == 0 else 0
        return (offer.quote.total, waste_rank, ends)

    for lp_id, offers in offers_by_item.items():
        if offers:
            best[lp_id] = min(offers, key=_offer_rank)
    return best


def _all_hard_pass(ev: Evaluation) -> bool:
    return (
        ev.category == "PASS"
        and ev.stock == "PASS"
        and ev.budget == "PASS"
        and not ev.missing
        and all(v == "PASS" for v in ev.specs.values())
    )


def rank_candidates(
    evals: list[tuple[CartItem, Evaluation, Offer]],
) -> list[tuple[CartItem, Evaluation, Offer]]:
    """Keeps only candidates passing ALL hard constraints, sorted by lowest total then highest soft_met."""
    passing = [entry for entry in evals if _all_hard_pass(entry[1])]
    passing.sort(key=lambda entry: (entry[2].quote.total, -entry[1].soft_met))
    return passing
