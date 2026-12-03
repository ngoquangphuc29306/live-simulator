"""Deterministic KOL/KOC-aware recommendation & ranking for lives, schedules, creators, and live products."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from livedeal.constraints import _comparable, _words
from livedeal.models import BuyerPreferences, CartItem, Creator, FavoriteCreator, Live


_CATEGORY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "gia dụng": ("gia dụng", "nhà bếp", "nồi chiên", "máy xay", "ấm siêu tốc", "bếp", "home_appliance", "appliance", "air_fryer", "kitchen"),
    "thời trang": ("thời trang", "áo", "quần", "váy", "đầm", "giày", "dép", "túi", "fashion", "apparel", "clothing"),
    "mỹ phẩm": ("mỹ phẩm", "làm đẹp", "son", "kem", "serum", "chống nắng", "skincare", "beauty", "cosmetic"),
    "công nghệ": ("công nghệ", "điện tử", "tai nghe", "điện thoại", "sạc", "loa", "laptop", "tech", "electronics"),
    "mẹ và bé": ("mẹ và bé", "tã", "sữa", "bỉm", "đồ chơi", "baby", "mom"),
    "thực phẩm": ("thực phẩm", "đồ ăn", "ăn vặt", "cà phê", "trà", "food", "snack"),
}

_SPEC_ATTR_ALIASES: dict[str, tuple[str, ...]] = {
    "size": ("size", "kích cỡ", "kich co", "cỡ"),
    "color": ("color", "màu", "mau", "màu sắc", "mau sac"),
    "capacity_liter": ("capacity_liter", "capacity", "dung tích", "dung tich"),
    "warranty_months": ("warranty_months", "warranty", "bảo hành", "bao hanh"),
    "power_w": ("power_w", "power", "công suất", "cong suat"),
    "storage_gb": ("storage_gb", "storage", "bộ nhớ", "bo nho", "dung lượng"),
    "weight_kg": ("weight_kg", "weight", "khối lượng", "cân nặng"),
}

_SPEC_SHORT_LABELS: dict[str, str] = {
    "size": "Size",
    "color": "Màu",
    "capacity_liter": "Dung tích",
    "warranty_months": "Bảo hành",
    "power_w": "Công suất",
    "storage_gb": "Bộ nhớ",
    "weight_kg": "Cân nặng",
}


def _match_preferred_category(haystack: str, preferred_categories: list[str]) -> str | None:
    if not preferred_categories or not haystack:
        return None
    low_hay = haystack.lower()
    hay_words = set(_words(haystack))
    for raw_cat in preferred_categories:
        cat = str(raw_cat or "").strip()
        if not cat:
            continue
        cat_low = cat.lower()
        if cat_low in low_hay:
            return cat
        cat_words = [w for w in _words(cat) if len(w) >= 2]
        if cat_words and all(w in hay_words for w in cat_words):
            return cat
        for group_key, terms in _CATEGORY_SYNONYMS.items():
            if cat_low == group_key or any(t in cat_low for t in terms):
                if any(t in low_hay for t in terms):
                    return cat
    return None


def _match_preferred_specs(item: CartItem, preferred_specs: dict[str, Any]) -> list[str]:
    if not preferred_specs:
        return []
    matched: list[str] = []
    attrs_low = {str(k).lower(): v for k, v in (item.attributes or {}).items()}
    name_low = (item.name or "").lower()
    for key, wanted in preferred_specs.items():
        if wanted is None or str(wanted).strip() == "":
            continue
        aliases = _SPEC_ATTR_ALIASES.get(key, (key,))
        found_val = None
        for al in aliases:
            if al in attrs_low and attrs_low[al] not in (None, ""):
                found_val = attrs_low[al]
                break
        label = _SPEC_SHORT_LABELS.get(key, key)
        units = {"capacity_liter": "L", "warranty_months": " tháng", "power_w": "W", "storage_gb": "GB", "weight_kg": "kg"}
        if key in units:
            actual, limit = _comparable(found_val), _comparable(wanted)
            if not isinstance(actual, float) or not isinstance(limit, float):
                continue
            upper_bound = key == "weight_kg"
            if (actual <= limit if upper_bound else actual >= limit):
                matched.append(f"{label} {'≤' if upper_bound else '≥'} {limit:g}{units[key]}")
        elif key == "size":
            target = str(wanted).strip().casefold()
            if found_val is not None:
                matches = str(found_val).strip().casefold() == target
            else:
                matches = target in _words(name_low)
            if matches:
                matched.append(f"{label} {wanted}")
        else:
            w_str = str(wanted).strip().lower()
            if found_val is not None and w_str in str(found_val).strip().lower():
                matched.append(f"{label} {wanted}")
            elif key == "color" and found_val is None and f" {w_str} " in f" {name_low} ":
                matched.append(f"{label} {wanted}")
    return matched


class RankedLive(BaseModel):
    live: Live
    score: float
    is_favorite_creator: bool = False
    match_reasons: list[str] = Field(default_factory=list)


class RecommendedProduct(BaseModel):
    live: Live
    item: CartItem
    score: float
    is_favorite_creator: bool = False
    match_reasons: list[str] = Field(default_factory=list)


def _favorite_sets(favorites: list[FavoriteCreator]) -> tuple[set[str], set[str]]:
    fav_hosts = {f.creator_id for f in favorites if f.kind == "host"}
    fav_shops = {f.shop_id for f in favorites} | {f.creator_id for f in favorites if f.kind == "shop"}
    return fav_hosts, fav_shops


def is_favorite_live(live: Live, favorites: list[FavoriteCreator]) -> bool:
    fav_hosts, fav_shops = _favorite_sets(favorites)
    return (live.host_id is not None and live.host_id in fav_hosts) or (live.shop_id in fav_shops)


def _keyword_score(query: str | None, text: str) -> tuple[float, int]:
    if not query or not query.strip():
        return 0.0, 0
    q_words = [w for w in _words(query) if len(w) >= 2]
    if not q_words:
        return 0.0, 0
    t_words = set(_words(text))
    hits = sum(1 for w in q_words if w in t_words)
    if hits == 0:
        return 0.0, 0
    ratio = hits / len(q_words)
    return round(30.0 * ratio, 2), hits


def rank_lives(
    lives: list[Live],
    favorites: list[FavoriteCreator],
    *,
    query: str | None = None,
    now: datetime | None = None,
    favorite_only: bool = False,
    preferences: BuyerPreferences | None = None,
) -> list[RankedLive]:
    """Ranks active and upcoming livestreams, boosting favorite KOL/KOCs, buyer categories, and imminent schedules."""
    ts = now or datetime.now(UTC)
    ranked: list[RankedLive] = []
    pref_cats = list(preferences.preferred_categories) if preferences else []

    for live in lives:
        if live.status == "ended":
            continue
        fav = is_favorite_live(live, favorites)
        if favorite_only and not fav:
            continue

        score = 0.0
        reasons: list[str] = []

        if fav:
            score += 60.0
            label = live.host_name or live.shop_name
            reasons.append(f"KOL/KOC yêu thích ({label})")

        if live.status == "live":
            score += 35.0
            reasons.append("Đang phát trực tiếp")
        elif live.status == "scheduled":
            score += 18.0
            if live.scheduled_start_time is not None:
                sched = live.scheduled_start_time if live.scheduled_start_time.tzinfo else live.scheduled_start_time.replace(tzinfo=UTC)
                hours_away = (sched - ts).total_seconds() / 3600.0
                if 0 <= hours_away <= 2:
                    score += 12.0
                    reasons.append("Sắp lên sóng trong 2 giờ tới")
                elif 0 <= hours_away <= 24:
                    score += 6.0
                    reasons.append("Lịch phát trong 24 giờ tới")
                else:
                    reasons.append("Lịch sắp phát")

        haystack = " ".join([live.title, live.shop_name, live.host_name or "", *live.tags])
        matched_cat = _match_preferred_category(haystack, pref_cats)
        if matched_cat:
            score += 22.0
            reasons.append(f"Hợp gu: {matched_cat}")

        kw_score, hits = _keyword_score(query, haystack)
        if hits > 0:
            score += kw_score
            reasons.append("Khớp chủ đề bạn tìm")

        ranked.append(RankedLive(live=live, score=score, is_favorite_creator=fav, match_reasons=reasons))

    def _sort_key(r: RankedLive):
        sched = r.live.scheduled_start_time or datetime(9999, 12, 31, tzinfo=UTC)
        if sched.tzinfo is None:
            sched = sched.replace(tzinfo=UTC)
        return (-r.score, 0 if r.live.status == "live" else 1, sched, r.live.title)

    ranked.sort(key=_sort_key)
    return ranked


def rank_creators(
    creators: list[Creator],
    favorites: list[FavoriteCreator],
    *,
    query: str | None = None,
) -> list[tuple[Creator, bool]]:
    """Orders creators: favorites first, then live now, upcoming schedule, rating."""
    fav_ids = {f.creator_id for f in favorites}
    fav_shops = {f.shop_id for f in favorites}
    rows: list[tuple[float, Creator, bool]] = []
    for c in creators:
        is_fav = c.creator_id in fav_ids or (c.kind == "shop" and c.shop_id in fav_shops)
        score = (100.0 if is_fav else 0.0) + c.active_live_count * 25.0 + c.upcoming_live_count * 10.0 + float(c.rating or 0.0) * 3.0
        kw, _ = _keyword_score(query, " ".join([c.name, c.shop_name, *c.tags]))
        score += kw
        rows.append((score, c, is_fav))
    rows.sort(key=lambda r: (-r[0], r[1].name.lower()))
    return [(c, is_fav) for _, c, is_fav in rows]


async def recommend_products_in_lives(
    client: Any,
    lives: list[Live],
    favorites: list[FavoriteCreator],
    *,
    query: str | None = None,
    max_total_vnd: int | None = None,
    max_unit_price_vnd: int | None = None,
    quantity: int = 1,
    hunt: bool = False,
    limit_lives: int = 6,
    limit_items: int = 8,
    now: datetime | None = None,
    preferences: BuyerPreferences | None = None,
) -> list[RecommendedProduct]:
    """Screen listed prices for discovery. Only a later platform quote can authorize checkout."""
    ranked_lives = rank_lives(lives, favorites, query=None, now=now, preferences=preferences)[:limit_lives]
    if not ranked_lives:
        return []

    async def _fetch(rl: RankedLive) -> tuple[RankedLive, list[CartItem]]:
        try:
            items = await client.get_cart(rl.live.live_id)
            return rl, items
        except Exception:
            return rl, []

    fetched = await asyncio.gather(*(_fetch(rl) for rl in ranked_lives))
    recommendations: list[RecommendedProduct] = []
    # Convert the merchandise budget to an integer per-item ceiling before ranking.
    limits = [v for v in (max_unit_price_vnd, max_total_vnd // quantity if max_total_vnd is not None else None)
              if v is not None]
    listed_price_limit = min(limits, default=None)
    q_words = [w for w in _words(query or "") if len(w) >= 2]
    pref_cats = list(preferences.preferred_categories) if preferences else []
    pref_budget = preferences.default_max_total_vnd if preferences else None
    pref_specs = dict(preferences.preferred_specs) if preferences else {}
    bought_ids = {
        str(p.get("productId") or p.get("product_id") or "")
        for p in (preferences.recent_purchases if preferences else [])
        if p.get("productId") or p.get("product_id")
    }
    bought_names = {
        str(p.get("name") or "").strip().lower()
        for p in (preferences.recent_purchases if preferences else [])
        if p.get("name")
    }

    for rl, items in fetched:
        for item in items:
            if item.stock <= 0:
                continue
            item_hay = f"{item.name} {item.category or ''}"
            kw_score, hits = _keyword_score(query, item_hay)
            if q_words:
                # Reject obvious accessory mismatches when head noun differs completely and hit rate is weak
                name_words = _words(item.name)
                if hits == 0:
                    continue
                if len(q_words) >= 2 and hits < max(1, (len(q_words) + 1) // 2) and (not name_words or name_words[0] != q_words[0]):
                    continue

            score = 0.0
            reasons: list[str] = []
            if rl.is_favorite_creator:
                score += 45.0
                reasons.append(f"Từ KOC yêu thích ({rl.live.host_name or rl.live.shop_name})")

            matched_cat = _match_preferred_category(f"{item_hay} {rl.live.title} {' '.join(rl.live.tags)}", pref_cats)
            if matched_cat:
                score += 22.0
                reasons.append(f"Hợp gu: {matched_cat}")

            spec_hits = _match_preferred_specs(item, pref_specs)
            if spec_hits:
                score += min(18.0, 12.0 * len(spec_hits))
                reasons.append(f"Khớp thông số đã lưu ({', '.join(spec_hits[:2])})")

            if rl.live.status == "live":
                score += 20.0
                reasons.append("Đang mở bán trực tiếp")
            else:
                score += 10.0
                reasons.append("Trong lịch live sắp phát")

            score += kw_score
            if item.is_pinned:
                score += 8.0
                reasons.append("Đang ghim trên live")

            if item.original_price > item.price:
                pct = int(round((item.original_price - item.price) * 100 / item.original_price))
                if pct >= 5:
                    score += min(15.0, pct * 0.5)
                    reasons.append(f"Giảm {pct}% giá live")

            if listed_price_limit is not None and item.price > listed_price_limit:
                if not hunt:
                    continue
                reasons.insert(0, "Giá hiện tại vượt mức yêu cầu · chờ deal đủ điều kiện")
            eff_budget = listed_price_limit if listed_price_limit is not None else pref_budget
            if eff_budget is not None:
                is_profile_budget = listed_price_limit is None
                if item.price <= eff_budget:
                    score += 18.0 if is_profile_budget else 25.0
                    reasons.append("Trong tầm giá quen thuộc" if is_profile_budget else "Giá niêm yết trong mức yêu cầu")
                elif is_profile_budget and item.price <= eff_budget * 115 // 100:
                    score += 5.0
                    reasons.append("Gần ngân sách (chờ mã giảm giá)")
                else:
                    score -= 10.0 if is_profile_budget else 20.0

            if (item.product_id and item.product_id in bought_ids) or (item.name and item.name.strip().lower() in bought_names):
                score -= 15.0
                reasons.append("Bạn đã mua gần đây")

            recommendations.append(
                RecommendedProduct(
                    live=rl.live,
                    item=item,
                    score=score,
                    is_favorite_creator=rl.is_favorite_creator,
                    match_reasons=reasons,
                )
            )

    recommendations.sort(key=lambda r: (listed_price_limit is not None and r.item.price > listed_price_limit,
                                        -r.score, r.item.price, r.item.name))
    return recommendations[:limit_items]
