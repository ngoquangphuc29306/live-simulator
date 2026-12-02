"""Deterministic KOL/KOC-aware recommendation & ranking for lives, schedules, creators, and live products."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from livedeal.constraints import _words
from livedeal.models import CartItem, Creator, FavoriteCreator, Live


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
) -> list[RankedLive]:
    """Ranks active and upcoming livestreams, boosting favorite KOL/KOCs and imminent schedules."""
    ts = now or datetime.now(UTC)
    ranked: list[RankedLive] = []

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
                    reasons.append("Lịch phát trong hôm nay")
                else:
                    reasons.append("Lịch sắp phát")

        haystack = " ".join([live.title, live.shop_name, live.host_name or "", *live.tags])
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
    limit_lives: int = 6,
    limit_items: int = 8,
    now: datetime | None = None,
) -> list[RecommendedProduct]:
    """Fetches live carts in parallel for top ranked lives and recommends matching products."""
    ranked_lives = rank_lives(lives, favorites, query=None, now=now)[:limit_lives]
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
    q_words = [w for w in _words(query or "") if len(w) >= 2]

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

            if max_total_vnd is not None:
                if item.price <= max_total_vnd:
                    score += 25.0
                    reasons.append("Trong ngân sách")
                elif item.price <= int(max_total_vnd * 1.15):
                    score += 5.0
                    reasons.append("Gần ngân sách (chờ mã giảm giá)")
                else:
                    score -= 20.0

            recommendations.append(
                RecommendedProduct(
                    live=rl.live,
                    item=item,
                    score=score,
                    is_favorite_creator=rl.is_favorite_creator,
                    match_reasons=reasons,
                )
            )

    recommendations.sort(key=lambda r: (-r.score, r.item.price, r.item.name))
    return recommendations[:limit_items]
