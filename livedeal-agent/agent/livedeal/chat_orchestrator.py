"""Layer-1 Conversational Orchestrator for LiveHunt Chatbot.

Coordinates discovery (active/upcoming lives, live products, KOL/KOC creators),
buyer personalization (favorite creators stored in agent-db), multi-turn draft refinement,
and closed-loop interaction with Layer-2 LangGraph hunting workers.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from livedeal.console_api import ApiError, FINISHED, NOT_RUNNING, SCOPE_FOR, condition_label, evidence_line, money
from livedeal.db import BuyerPreference, ChatMessage, ChatSession, Database, Grant, Task
from livedeal.llm import LlmProtocol, extract_money_amounts_vnd, parse_request_flexible
from livedeal.models import (
    BuyerPreferences,
    CartItem,
    Creator,
    FavoriteCreator,
    HardConstraints,
    Live,
    Permissions,
    ProductQuery,
    ShoppingTask,
    SpecConstraint,
)
from livedeal.recommender import is_favorite_live, rank_creators, rank_lives, recommend_products_in_lives

log = logging.getLogger(__name__)

CHAT_INTENT_PROMPT_ID = "chat_intent_v1"

CHAT_INTENT_SYSTEM = """Bạn là bộ phân loại ý định cho chatbot trợ lý săn deal livestream LiveHunt.
Phân tích tin nhắn tiếng Việt của người mua cùng ngữ cảnh hiện tại sang JSON.

Các intent hợp lệ:
- "discover_lives": hỏi danh sách live đang phát, lịch live sắp diễn ra, hoặc hỏi KOC/KOL mình thích có live không.
- "discover_creators": hỏi danh sách KOL/KOC/shop nổi bật hoặc xem danh sách KOC yêu thích.
- "discover_products": hỏi tìm / gợi ý sản phẩm đang bán trong live (vd "tìm nồi chiên dưới 1,5tr", "có son môi không", "đề xuất giúp mình").
- "favorite_add": muốn thêm/theo dõi một KOL/KOC/shop vào danh sách yêu thích (ghi tên vào creator_query).
- "favorite_remove": muốn bỏ thích một KOL/KOC/shop (ghi tên vào creator_query).
- "configure_or_hunt": muốn săn một món cụ thể / bổ sung ngân sách, thông số, số lượng, chế độ chốt đơn cho bản nháp đang thảo luận.
- "start_hunt": xác nhận bắt đầu chạy săn deal ngay ("ok săn đi", "bắt đầu đi", "triển thôi").
- "update_running_task": đang có task chạy và người dùng muốn nâng/đổi ngân sách hoặc đổi chế độ ("nâng lên 1,7 triệu đi", "sửa ngân sách thành 1tr650").
- "confirm_card": đồng ý chốt/đặt đơn trên thẻ xác nhận đang chờ ("chốt đi", "đặt đi", "xác nhận").
- "reject_card": từ chối thẻ xác nhận đang chờ ("thôi bỏ qua", "từ chối", "không mua mẫu này").
- "accept_approx": chấp nhận thông số ước lượng người bán vừa nói ("chấp nhận đi", "ok tầm đó được").
- "reask_approx": muốn agent hỏi lại shop cho chắc chắn ("hỏi lại cho chắc đi").
- "stop_task": dừng/ngưng/huỷ/tắt task săn deal đang chạy ("ngưng task", "ngưng đi", "dừng lại", "tắt săn", "thôi không săn nữa").
- "help": chào hỏi, hỏi cách dùng, hoặc câu chưa rõ ý.

Quy tắc:
- Đặt favorite_only=true nếu người dùng chỉ hỏi về KOL/KOC yêu thích / đang theo dõi của họ.
- Đặt status_filter="scheduled" nếu chỉ hỏi lịch sắp tới; "live" nếu chỉ hỏi đang phát; "live,scheduled" nếu hỏi chung.
- Nếu có nhắc số tiền thì đặt budget_vnd (số nguyên VND), không thì null."""


class ChatTurnIntent(BaseModel):
    intent: Literal[
        "discover_lives",
        "discover_creators",
        "discover_products",
        "favorite_add",
        "favorite_remove",
        "configure_or_hunt",
        "start_hunt",
        "update_running_task",
        "confirm_card",
        "reject_card",
        "accept_approx",
        "reask_approx",
        "stop_task",
        "help",
    ] = "help"
    query: str | None = None
    creator_query: str | None = None
    favorite_only: bool = False
    status_filter: Literal["live", "scheduled", "live,scheduled"] = "live,scheduled"
    budget_vnd: int | None = None
    close_mode: Literal["auto_order", "confirm_first"] | None = None


def _fmt_time_vn(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    # Display UTC+7 (Asia/Ho_Chi_Minh) cleanly
    from datetime import timedelta
    local = (dt if dt.tzinfo else dt.replace(tzinfo=UTC)) + timedelta(hours=7)
    return local.strftime("%H:%M %d/%m")


def _live_card(live: Live, *, is_favorite: bool = False, reasons: list[str] | None = None) -> dict[str, Any]:
    creator_id = live.host_id or live.shop_id
    creator_kind = "host" if live.host_id else "shop"
    creator_name = live.host_name or live.shop_name
    return {
        "type": "live_card",
        "liveId": live.live_id,
        "shopId": live.shop_id,
        "shopName": live.shop_name,
        "hostId": live.host_id,
        "hostName": live.host_name,
        "creatorId": creator_id,
        "creatorKind": creator_kind,
        "creatorName": creator_name,
        "title": live.title,
        "status": live.status,
        "scheduledAtText": _fmt_time_vn(live.scheduled_start_time),
        "thumbnailUrl": live.thumbnail_url,
        "tags": list(live.tags),
        "isFavorite": is_favorite,
        "reasons": reasons or [],
        "livePath": f"/live/{live.live_id}",
        "actions": [
            {"label": "Xem sản phẩm", "style": "primary", "actionType": "inspect_live", "payload": {"liveId": live.live_id}},
            {
                "label": "★ Đã thích KOC" if is_favorite else "☆ Thích KOC",
                "style": "ghost",
                "actionType": "toggle_favorite",
                "payload": {
                    "creatorId": creator_id,
                    "kind": creator_kind,
                    "name": creator_name,
                    "shopId": live.shop_id,
                    "shopName": live.shop_name,
                },
            },
            {"label": "Mở live", "style": "link", "actionType": "navigate", "payload": {"path": f"/live/{live.live_id}"}},
        ],
    }


def _product_card(
    item: CartItem,
    live: Live,
    *,
    is_favorite: bool = False,
    reasons: list[str] | None = None,
) -> dict[str, Any]:
    discount_pct = 0
    if item.original_price > item.price > 0:
        discount_pct = int(round((item.original_price - item.price) * 100 / item.original_price))
    return {
        "type": "product_card",
        "liveId": live.live_id,
        "liveTitle": live.title,
        "liveStatus": live.status,
        "shopId": live.shop_id,
        "shopName": live.shop_name,
        "hostName": live.host_name,
        "isFavoriteCreator": is_favorite,
        "liveProductId": item.live_product_id,
        "productId": item.product_id,
        "name": item.name,
        "category": item.category,
        "price": item.price,
        "originalPrice": item.original_price,
        "discountPct": discount_pct,
        "stock": item.stock,
        "isPinned": item.is_pinned,
        "attributes": dict(item.attributes),
        "reasons": reasons or [],
        "actions": [
            {
                "label": "🎯 Săn đích danh",
                "style": "primary",
                "actionType": "select_product",
                "payload": {
                    "liveId": live.live_id,
                    "shopId": live.shop_id,
                    "liveProductId": item.live_product_id,
                    "productId": item.product_id,
                    "name": item.name,
                    "price": item.price,
                    "category": item.category,
                    "liveTitle": live.title,
                    "liveStatus": live.status,
                },
            },
            {"label": "Mở live", "style": "link", "actionType": "navigate", "payload": {"path": f"/live/{live.live_id}"}},
        ],
    }


def _creator_card(creator: Creator, *, is_favorite: bool) -> dict[str, Any]:
    return {
        "type": "creator_card",
        "creatorId": creator.creator_id,
        "kind": creator.kind,
        "name": creator.name,
        "shopId": creator.shop_id,
        "shopName": creator.shop_name,
        "avatarUrl": creator.avatar_url,
        "rating": creator.rating,
        "activeLiveCount": creator.active_live_count,
        "upcomingLiveCount": creator.upcoming_live_count,
        "tags": list(creator.tags),
        "isFavorite": is_favorite,
        "actions": [
            {
                "label": "★ Bỏ thích" if is_favorite else "☆ Yêu thích",
                "style": "ghost" if is_favorite else "primary",
                "actionType": "toggle_favorite",
                "payload": {
                    "creatorId": creator.creator_id,
                    "kind": creator.kind,
                    "name": creator.name,
                    "shopId": creator.shop_id,
                    "shopName": creator.shop_name,
                },
            },
            {
                "label": "Xem lịch live",
                "style": "ghost",
                "actionType": "discover_lives",
                "payload": {"hostId": creator.creator_id if creator.kind == "host" else None, "shopId": creator.shop_id},
            },
        ],
    }


def _draft_card(draft: dict[str, Any]) -> dict[str, Any]:
    specs = draft.get("specs") or []
    spec_labels = [condition_label(s) for s in specs]
    budget = draft.get("maxTotalVnd")
    mode = draft.get("closeMode") or "confirm_first"
    return {
        "type": "draft_card",
        "liveId": draft.get("liveId"),
        "liveTitle": draft.get("liveTitle"),
        "liveStatus": draft.get("liveStatus"),
        "targetLiveProductId": draft.get("targetLiveProductId"),
        "targetProductName": draft.get("targetProductName") or draft.get("productQuery"),
        "maxTotalVnd": budget,
        "quantity": draft.get("quantity") or 1,
        "closeMode": mode,
        "specLabels": spec_labels,
        "customNotes": draft.get("customNotes") or [],
    }


def _fallback_intent(text: str, *, active_state: dict[str, Any] | None) -> ChatTurnIntent:
    """Deterministic Vietnamese intent router used when LLM is unavailable or fails."""
    low = text.strip().lower()
    moneys = extract_money_amounts_vnd(text)
    budget = moneys[0] if moneys else None

    stop_words = (
        "ngưng", "ngung", "ngừng", "dừng", "dung lai", "dung san", "dung task",
        "thôi không săn", "thoi khong san", "huỷ task", "huy task", "hủy task",
        "huỷ săn", "huy san", "hủy săn", "tắt task", "tat task", "tắt săn", "tat san",
        "stop", "cancel",
    )
    if any(w in low for w in stop_words):
        if active_state or any(k in low for k in ("task", "săn", "san", "agent", "ngưng", "ngung", "dừng", "stop")):
            return ChatTurnIntent(intent="stop_task")

    if active_state:
        status = active_state.get("status")
        if status == "AWAITING_CONFIRMATION":
            if any(w in low for w in ("chốt", "xác nhận", "đặt đi", "ok đặt", "mua đi", "confirm")):
                return ChatTurnIntent(intent="confirm_card")
            if any(w in low for w in ("từ chối", "không mua", "bỏ qua", "reject")):
                return ChatTurnIntent(intent="reject_card")
        if status == "ASKING_USER":
            uq_reason = (active_state.get("question_for_user") or {}).get("reason_code")
            if uq_reason == "CONFIRM_APPROX_FACT":
                if any(w in low for w in ("chấp nhận", "ok", "đồng ý", "được")):
                    return ChatTurnIntent(intent="accept_approx")
                if any(w in low for w in ("hỏi lại", "không", "chắc chắn")):
                    return ChatTurnIntent(intent="reask_approx")
        if budget and any(w in low for w in ("nâng", "tăng", "sửa ngân sách", "đổi ngân sách", "lên")):
            return ChatTurnIntent(intent="update_running_task", budget_vnd=budget)

    if any(w in low for w in ("bắt đầu săn", "săn đi", "chạy đi", "triển đi", "ok săn")):
        return ChatTurnIntent(intent="start_hunt")

    if any(w in low for w in ("bỏ thích", "bỏ theo dõi", "xóa koc", "xoá koc", "xóa kol", "xoá kol")):
        cleaned = re.sub(r"(?:bỏ thích|bỏ theo dõi|xóa|xoá|koc|kol|shop)", "", low).strip()
        return ChatTurnIntent(intent="favorite_remove", creator_query=cleaned or None)

    if any(w in low for w in ("yêu thích", "theo dõi", "thích koc", "thích kol", "thích shop", "koc của tôi", "kol của tôi", "danh sách koc", "danh sách kol")):
        if any(w in low for w in ("lịch", "live", "đang phát", "sắp")):
            return ChatTurnIntent(intent="discover_lives", favorite_only=True, status_filter="live,scheduled")
        if any(w in low for w in ("thêm ", "thích ", "theo dõi ", "lưu ")) and not any(w in low for w in ("của tôi", "danh sách", "xem ")):
            cleaned = re.sub(r"(?:mình|tôi|muốn|thêm|lưu|thích|yêu thích|theo dõi|koc|kol|shop|vào danh sách)", "", low).strip()
            if cleaned:
                return ChatTurnIntent(intent="favorite_add", creator_query=cleaned)
        return ChatTurnIntent(intent="discover_creators")

    if any(w in low for w in ("lịch live", "sắp live", "sắp phát", "đang live", "phiên live", "có live nào", "xem live")):
        st: Literal["live", "scheduled", "live,scheduled"] = "live,scheduled"
        if any(w in low for w in ("lịch", "sắp")) and "đang" not in low:
            st = "scheduled"
        elif "đang" in low and not any(w in low for w in ("lịch", "sắp")):
            st = "live"
        return ChatTurnIntent(intent="discover_lives", status_filter=st)

    if any(w in low for w in ("kol", "koc", "người bán nổi bật", "shop nào")):
        return ChatTurnIntent(intent="discover_creators")

    if any(w in low for w in ("tìm", "gợi ý", "đề xuất", "muốn mua", "săn", "mua ", "cần ")) or budget is not None:
        return ChatTurnIntent(intent="discover_products", query=text.strip(), budget_vnd=budget)

    return ChatTurnIntent(intent="help")


def build_worker_state_message(task_dict: dict[str, Any], state_view: dict[str, Any]) -> dict[str, Any] | None:
    """Converts an actionable TaskWorker state (ASKING_USER, AWAITING_CONFIRMATION, ORDERED) into a rich chat payload."""
    status = state_view.get("status")
    task_id = task_dict.get("taskId")

    if status == "AWAITING_CONFIRMATION" and state_view.get("card"):
        card = state_view["card"]
        voucher = f" (đã áp mã {card['voucher_applied']})" if card.get("voucher_applied") else ""
        ev_lines = [evidence_line(e) for e in (card.get("evidence") or [])]
        return {
            "dedup_key": f"card:{card['card_id']}",
            "text": f"🎉 Đã tìm thấy deal khớp mọi điều kiện: **{card.get('name', 'Sản phẩm')}** — tổng **{money(card['total'])}**{voucher}, thanh toán COD. Bạn xác nhận đặt đơn nhé?",
            "cards": [{
                "type": "confirm_card",
                "taskId": task_id,
                "cardId": card["card_id"],
                "name": card.get("name"),
                "total": card["total"],
                "voucherApplied": card.get("voucher_applied"),
                "evidence": ev_lines,
                "expiresAt": card.get("expires_at"),
            }],
            "actions": [
                {"label": f"✅ Xác nhận {money(card['total'])}", "style": "primary", "actionType": "confirm_card", "payload": {"taskId": task_id, "cardId": card["card_id"]}},
                {"label": "❌ Từ chối", "style": "ghost", "actionType": "reject_card", "payload": {"taskId": task_id, "cardId": card["card_id"]}},
            ],
        }

    if status == "ASKING_USER" and state_view.get("question_for_user"):
        uq = state_view["question_for_user"]
        qid = uq.get("question_id", "")
        reason = uq.get("reason_code", "")
        data = uq.get("data") or {}
        actions: list[dict[str, Any]] = []
        cards: list[dict[str, Any]] = []

        if uq.get("permission"):
            perm = uq["permission"]
            actions = [
                {"label": "Cho phép", "style": "primary", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "answer": "yes", "grantPermission": perm}},
                {"label": "Không", "style": "ghost", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "answer": "no"}},
            ]
        elif reason == "PICK_TARGET_PRODUCT":
            for cand in data.get("candidates") or []:
                lp_id = cand["liveProductId"]
                actions.append({
                    "label": f"🎯 Chọn {cand['name']} ({money(cand['price'])})",
                    "style": "primary",
                    "actionType": "answer_prompt",
                    "payload": {"taskId": task_id, "questionId": qid, "choice": lp_id, "liveProductId": lp_id},
                })
        elif reason == "CONFIRM_APPROX_FACT":
            actions = [
                {"label": "✅ Chấp nhận mức này", "style": "primary", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "accept"}},
                {"label": "💬 Hỏi lại shop cho chắc", "style": "ghost", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "reask"}},
            ]
        elif reason == "OVER_BUDGET_OPTIONS":
            total = int(data.get("total") or 0)
            actions = [
                {"label": "⏳ Tiếp tục chờ voucher", "style": "ghost", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "wait"}},
                {"label": f"⬆️ Nâng ngân sách lên {money(total)}", "style": "primary", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "raise_budget", "maxTotalVnd": total}},
                {"label": "⏹️ Dừng săn", "style": "ghost", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "stop"}},
            ]
        elif reason == "OUT_OF_QUESTIONS_OPTIONS":
            actions = [
                {"label": "🎧 Tiếp tục nghe người bán", "style": "primary", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "wait"}},
                {"label": "⏹️ Dừng săn", "style": "ghost", "actionType": "answer_prompt", "payload": {"taskId": task_id, "questionId": qid, "choice": "stop"}},
            ]

        return {
            "dedup_key": f"uq:{qid}",
            "text": uq.get("text") or "Agent cần bạn phản hồi để tiếp tục:",
            "cards": cards,
            "actions": actions,
        }

    if status == "ORDERED" and state_view.get("order"):
        order = state_view["order"]
        oid = order.get("order_id")
        return {
            "dedup_key": f"order:{oid or order.get('order_code')}",
            "text": f"✅ Đã đặt đơn COD thành công! Mã đơn **{order.get('order_code') or oid}** — tổng **{money(int(order.get('total') or 0))}**.",
            "cards": [{
                "type": "order_card",
                "taskId": task_id,
                "orderId": oid,
                "orderCode": order.get("order_code"),
                "total": order.get("total"),
                "status": order.get("status"),
            }],
            "actions": (
                [{"label": "Huỷ đơn này", "style": "ghost", "actionType": "cancel_order", "payload": {"taskId": task_id, "orderId": oid}}]
                if oid else []
            ) + [{"label": "🔍 Săn deal khác", "style": "primary", "actionType": "discover_lives", "payload": {}}],
        }

    return None


class ChatOrchestrator:
    """Manages preferences, conversational sessions, recommendations, and Layer-2 hunting tasks."""

    def __init__(self, db: Database, runtime: Any, *, llm: LlmProtocol | None = None):
        self.db = db
        self.runtime = runtime
        self._llm = llm

    def _get_llm(self) -> LlmProtocol | None:
        if self._llm is not None:
            return self._llm
        getter = getattr(self.runtime, "_get_llm", None)
        if getter is not None:
            try:
                return getter()
            except Exception:
                return None
        return None

    # ---- Preferences (KOL / KOC Personalization) -------------------------

    async def get_preferences(self, account_id: str) -> BuyerPreferences:
        async with self.db.session() as s:
            row = await s.get(BuyerPreference, account_id)
        if row is None:
            return BuyerPreferences(account_id=account_id)
        favs = [FavoriteCreator.model_validate(f) for f in (row.favorite_creators or [])]
        return BuyerPreferences(
            account_id=account_id,
            favorite_creators=favs,
            preferred_categories=list(row.preferred_categories or []),
            default_max_total_vnd=row.default_max_total_vnd,
            default_close_mode="auto_order" if row.default_close_mode == "auto_order" else "confirm_first",
        )

    async def toggle_favorite_creator(self, account_id: str, creator: FavoriteCreator) -> tuple[bool, BuyerPreferences]:
        """Adds or removes creator from favorite list. Returns (is_now_favorite, updated_preferences)."""
        async with self.db.session.begin() as s:
            row = await s.get(BuyerPreference, account_id)
            if row is None:
                row = BuyerPreference(account_id=account_id, favorite_creators=[], preferred_categories=[])
                s.add(row)
            existing = [FavoriteCreator.model_validate(f) for f in (row.favorite_creators or [])]
            kept = [f for f in existing if not (f.creator_id == creator.creator_id and f.kind == creator.kind)]
            if len(kept) < len(existing):
                added = False
                new_list = kept
            else:
                added = True
                new_list = [*existing, creator.model_copy(update={"added_at": datetime.now(UTC)})]
            row.favorite_creators = [f.model_dump(mode="json", by_alias=True) for f in new_list]
            row.updated_at = datetime.now(UTC)
        return added, await self.get_preferences(account_id)

    async def remove_favorite_creator(self, account_id: str, creator_id: str) -> BuyerPreferences:
        async with self.db.session.begin() as s:
            row = await s.get(BuyerPreference, account_id)
            if row is not None:
                kept = [
                    f for f in (row.favorite_creators or [])
                    if f.get("creatorId") != creator_id and f.get("creator_id") != creator_id
                ]
                row.favorite_creators = kept
                row.updated_at = datetime.now(UTC)
        return await self.get_preferences(account_id)

    # ---- Session & Message Storage ---------------------------------------

    async def get_or_create_session(
        self,
        grant: Grant,
        client: Any,
        *,
        context: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> tuple[ChatSession, list[dict[str, Any]]]:
        clean_ctx = {k: v for k, v in (context or {}).items() if v is not None}
        async with self.db.session.begin() as s:
            session_row: ChatSession | None = None
            if session_id:
                cand = await s.get(ChatSession, session_id)
                if cand is not None and cand.account_id == grant.account_id:
                    session_row = cand
            if session_row is None:
                session_row = (
                    await s.scalars(
                        select(ChatSession)
                        .where(ChatSession.account_id == grant.account_id)
                        .order_by(ChatSession.updated_at.desc())
                        .limit(1)
                    )
                ).first()
            created = session_row is None
            if session_row is None:
                session_row = ChatSession(
                    session_id=f"chat_{uuid.uuid4().hex[:12]}",
                    account_id=grant.account_id,
                    grant_id=grant.id,
                    context=clean_ctx,
                    draft={},
                )
                s.add(session_row)
            else:
                session_row.grant_id = grant.id
                if clean_ctx:
                    session_row.context = {**(session_row.context or {}), **clean_ctx}
                session_row.updated_at = datetime.now(UTC)

        if created:
            await self._seed_greeting(session_row, grant, client)
        elif clean_ctx.get("liveId") and not session_row.active_task_id:
            # Update draft liveId silently when user navigates into a live room
            async with self.db.session.begin() as s:
                row = await s.get(ChatSession, session_row.session_id)
                if row is not None and row.draft.get("liveId") != clean_ctx["liveId"]:
                    row.draft = {**(row.draft or {}), "liveId": clean_ctx["liveId"]}
                    row.updated_at = datetime.now(UTC)

        # Keep active_task_id synced with any running task of this account (including tasks started from /console)
        running_tid = await self.resolve_active_task_id(grant.account_id, session_row.active_task_id)
        if running_tid != session_row.active_task_id:
            async with self.db.session.begin() as s:
                row = await s.get(ChatSession, session_row.session_id)
                if row is not None:
                    row.active_task_id = running_tid
                    row.updated_at = datetime.now(UTC)

        msgs = await self.list_messages(session_row.session_id)
        async with self.db.session() as s:
            fresh = await s.get(ChatSession, session_row.session_id)
        return fresh or session_row, msgs

    async def _seed_greeting(self, session_row: ChatSession, grant: Grant, client: Any) -> None:
        prefs = await self.get_preferences(grant.account_id)
        ctx = session_row.context or {}
        live_id = ctx.get("liveId")
        if live_id:
            try:
                live = await client.get_live(live_id)
                items = await client.get_cart(live_id)
                fav = is_favorite_live(live, prefs.favorite_creators)
                cards = [_product_card(i, live, is_favorite=fav) for i in items[:4]]
                text = (
                    f"Xin chào! Mình thấy bạn đang xem live **{live.title}** của **{live.host_name or live.shop_name}** "
                    f"({len(items)} sản phẩm trong giỏ). Bạn chọn món muốn săn đích danh hoặc nhắn yêu cầu cho mình nhé!"
                )
                actions = [
                    {"label": "🔴 Xem các live khác", "style": "ghost", "actionType": "discover_lives", "payload": {}},
                    {"label": "⭐ KOC yêu thích", "style": "ghost", "actionType": "discover_creators", "payload": {}},
                ]
                await self.append_message(session_row.session_id, "assistant", text, cards=cards, actions=actions)
                return
            except Exception:
                pass

        fav_note = (
            f" Bạn đang theo dõi {len(prefs.favorite_creators)} KOL/KOC yêu thích."
            if prefs.favorite_creators else ""
        )
        text = (
            f"Xin chào! Mình là **LiveHunt Agent** — trợ lý săn deal livestream.{fav_note} "
            "Bạn muốn mình tìm sản phẩm đang bán, xem lịch live của KOL/KOC, hay săn đích danh một món nào?"
        )
        actions = [
            {"label": "🔴 Live đang phát & Lịch live", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}},
            {"label": "⭐ KOL/KOC yêu thích", "style": "ghost", "actionType": "discover_creators", "payload": {}},
            {"label": "🔍 Gợi ý deal dưới 1,5tr", "style": "ghost", "actionType": "discover_products", "payload": {"maxTotalVnd": 1_500_000}},
        ]
        await self.append_message(session_row.session_id, "assistant", text, actions=actions)

    async def append_message(
        self,
        session_id: str,
        role: str,
        text: str,
        *,
        cards: list[dict[str, Any]] | None = None,
        actions: list[dict[str, Any]] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        async with self.db.session.begin() as s:
            msg = ChatMessage(
                session_id=session_id,
                role=role,
                text=text,
                cards=cards or [],
                actions=actions or [],
                task_id=task_id,
            )
            s.add(msg)
            await s.flush()
            return self._serialize_message(msg)

    async def list_messages(self, session_id: str, *, after_id: int = 0, limit: int = 80) -> list[dict[str, Any]]:
        async with self.db.session() as s:
            rows = (
                await s.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == session_id, ChatMessage.id > after_id)
                    .order_by(ChatMessage.id)
                    .limit(limit)
                )
            ).all()
        return [self._serialize_message(r) for r in rows]

    @staticmethod
    def _serialize_message(msg: ChatMessage) -> dict[str, Any]:
        at = msg.created_at if msg.created_at.tzinfo else msg.created_at.replace(tzinfo=UTC)
        return {
            "id": msg.id,
            "role": msg.role,
            "text": msg.text,
            "cards": msg.cards or [],
            "actions": msg.actions or [],
            "taskId": msg.task_id,
            "createdAt": at.isoformat(),
        }

    # ---- Main Conversational Turn ----------------------------------------

    async def handle_turn(
        self,
        session_id: str,
        grant: Grant,
        client: Any,
        *,
        text: str | None = None,
        action: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        async with self.db.session() as s:
            session_row = await s.get(ChatSession, session_id)
        if session_row is None or session_row.account_id != grant.account_id:
            raise ApiError(404, "SESSION_NOT_FOUND", "Không tìm thấy phiên hội thoại")

        if context:
            clean_ctx = {k: v for k, v in context.items() if v is not None}
            if clean_ctx:
                async with self.db.session.begin() as s:
                    row = await s.get(ChatSession, session_id)
                    if row is not None:
                        row.context = {**(row.context or {}), **clean_ctx}
                        row.updated_at = datetime.now(UTC)
                        session_row = row

        emitted: list[dict[str, Any]] = []
        if text and text.strip():
            emitted.append(await self.append_message(session_id, "user", text.strip()))

        if action and action.get("type"):
            reply = await self._handle_action(session_row, grant, client, action["type"], action.get("payload") or {})
            emitted.append(reply)
        elif text and text.strip():
            reply = await self._handle_text(session_row, grant, client, text.strip())
            emitted.append(reply)
        else:
            raise ApiError(400, "EMPTY_TURN", "Cần nhập tin nhắn hoặc chọn một hành động")

        async with self.db.session() as s:
            latest_session = await s.get(ChatSession, session_id)
        resolved_tid = await self.resolve_active_task_id(
            grant.account_id,
            latest_session.active_task_id if latest_session else None,
        )
        active_task = await self._active_task_summary(resolved_tid)
        return {
            "sessionId": session_id,
            "messages": emitted,
            "draft": (latest_session.draft if latest_session else {}) or {},
            "activeTask": active_task,
        }

    async def _active_task_summary(self, task_id: str | None) -> dict[str, Any] | None:
        if not task_id:
            return None
        state = await self.runtime.get_state(task_id)
        if state is None:
            return None
        return {"taskId": task_id, **state}

    async def resolve_active_task_id(self, account_id: str, preferred_task_id: str | None = None) -> str | None:
        """Finds a live running task for this account across chat sessions and /console."""
        if preferred_task_id:
            st = await self.runtime.get_state(preferred_task_id)
            if st is not None and st.get("status") not in FINISHED:
                return preferred_task_id
        async with self.db.session() as s:
            rows = (
                await s.execute(
                    select(Task, Grant.account_id)
                    .join(Grant, Grant.id == Task.grant_id)
                    .where(Task.status.not_in(NOT_RUNNING))
                )
            ).all()
        for task_row, acc_id in rows:
            if acc_id != account_id:
                continue
            st = await self.runtime.get_state(task_row.task_id)
            if st is not None and st.get("status") not in FINISHED:
                return task_row.task_id
        return None

    async def stop_running_task(
        self,
        account_id: str,
        *,
        task_id: str | None = None,
        session_id: str | None = None,
    ) -> tuple[bool, str | None, dict[str, Any] | None]:
        """Reliably stops the buyer's running task (even if started in another session or worker already exited)."""
        target_id = task_id
        if target_id:
            # Verify ownership before stopping
            async with self.db.session() as s:
                row = (
                    await s.execute(
                        select(Task, Grant.account_id)
                        .join(Grant, Grant.id == Task.grant_id)
                        .where(Task.task_id == target_id)
                    )
                ).first()
            if row is None or row[1] != account_id:
                raise ApiError(404, "TASK_NOT_FOUND", "Không tìm thấy task của tài khoản này")
        else:
            pref = None
            if session_id:
                async with self.db.session() as s:
                    sess = await s.get(ChatSession, session_id)
                    if sess and sess.account_id == account_id:
                        pref = sess.active_task_id
            target_id = await self.resolve_active_task_id(account_id, pref)

        if not target_id:
            return False, None, None

        ordering_in_flight = False
        try:
            await self.runtime.submit_user_action(target_id, {"type": "USER_STOPPED"})
            st = await self.runtime.get_state(target_id)
            if st and st.get("status") == "ORDERING":
                ordering_in_flight = True
        except ApiError as err:
            if err.code != "NOT_RUNNING":
                raise

        async with self.db.session.begin() as s:
            task_row = await s.get(Task, target_id)
            if task_row is not None and task_row.status not in FINISHED and not ordering_in_flight:
                task_row.status = "ENDED"
            sessions = (
                await s.scalars(
                    select(ChatSession).where(
                        ChatSession.account_id == account_id,
                        ChatSession.active_task_id == target_id,
                    )
                )
            ).all()
            for sess in sessions:
                if not ordering_in_flight:
                    sess.active_task_id = None
                    sess.updated_at = datetime.now(UTC)

        msg = None
        if session_id:
            text = (
                "⏹️ Đã gửi yêu cầu ngưng task. Một đơn hàng đang gửi đi nên Agent sẽ chỉ kiểm tra kết quả đơn rồi dừng hẳn."
                if ordering_in_flight
                else "⏹️ Đã ngưng task săn deal theo yêu cầu của bạn."
            )
            msg = await self.append_message(
                session_id,
                "assistant",
                text,
                task_id=target_id,
                actions=[
                    {"label": "🔴 Xem live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {}},
                    {"label": "🔍 Gợi ý deal khác", "style": "ghost", "actionType": "discover_products", "payload": {}},
                ],
            )
        return True, target_id, msg

    async def _save_draft(self, session_id: str, draft: dict[str, Any], *, active_task_id: str | None = "__keep__") -> None:
        async with self.db.session.begin() as s:
            row = await s.get(ChatSession, session_id)
            if row is not None:
                row.draft = draft
                if active_task_id != "__keep__":
                    row.active_task_id = active_task_id
                row.updated_at = datetime.now(UTC)

    # ---- Structured Action Fast-Path (0 LLM calls) -----------------------

    async def _handle_action(
        self,
        session_row: ChatSession,
        grant: Grant,
        client: Any,
        action_type: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        sid = session_row.session_id
        prefs = await self.get_preferences(grant.account_id)
        draft = dict(session_row.draft or {})

        if action_type == "discover_lives":
            return await self._do_discover_lives(
                sid, client, prefs,
                status=payload.get("status") or "live,scheduled",
                shop_id=payload.get("shopId"),
                host_id=payload.get("hostId"),
                q=payload.get("q"),
                favorite_only=bool(payload.get("favoriteOnly")),
            )

        if action_type == "discover_creators":
            return await self._do_discover_creators(sid, client, prefs, q=payload.get("q"))

        if action_type == "discover_products":
            return await self._do_discover_products(
                sid, client, prefs,
                query=payload.get("query"),
                max_total_vnd=payload.get("maxTotalVnd"),
                live_id=payload.get("liveId") or (session_row.context or {}).get("liveId"),
            )

        if action_type == "inspect_live":
            live_id = payload.get("liveId") or (session_row.context or {}).get("liveId")
            if not live_id:
                return await self.append_message(sid, "assistant", "Mình chưa rõ phiên live nào. Bạn chọn một live trong danh sách nhé!")
            live = await client.get_live(live_id)
            items = await client.get_cart(live_id)
            fav = is_favorite_live(live, prefs.favorite_creators)
            draft["liveId"] = live.live_id
            draft["shopId"] = live.shop_id
            draft["liveTitle"] = live.title
            draft["liveStatus"] = live.status
            await self._save_draft(sid, draft)
            if not items:
                return await self.append_message(
                    sid, "assistant",
                    f"Phiên live **{live.title}** hiện chưa có sản phẩm nào trong giỏ live. Bạn muốn xem các live khác không?",
                    actions=[{"label": "🔴 Xem live khác", "style": "primary", "actionType": "discover_lives", "payload": {}}],
                )
            cards = [_product_card(i, live, is_favorite=fav) for i in items[:8]]
            return await self.append_message(
                sid, "assistant",
                f"Giỏ live **{live.title}** ({live.host_name or live.shop_name}) đang có **{len(items)} sản phẩm**. Bấm **🎯 Săn đích danh** vào món bạn muốn nhé:",
                cards=cards,
            )

        if action_type == "select_product":
            lp_id = payload.get("liveProductId")
            live_id = payload.get("liveId") or draft.get("liveId")
            name = payload.get("name") or "Sản phẩm đã chọn"
            price = int(payload.get("price") or 0)
            draft.update({
                "liveId": live_id,
                "shopId": payload.get("shopId") or draft.get("shopId"),
                "liveTitle": payload.get("liveTitle") or draft.get("liveTitle"),
                "liveStatus": payload.get("liveStatus") or draft.get("liveStatus") or "live",
                "targetLiveProductId": lp_id,
                "targetProductId": payload.get("productId"),
                "targetProductName": name,
                "productQuery": name,
                "category": payload.get("category"),
                "itemPrice": price,
                "quantity": draft.get("quantity") or 1,
                "closeMode": draft.get("closeMode") or prefs.default_close_mode,
            })
            if not draft.get("maxTotalVnd") and price > 0:
                suggested = price + 20_000
                grant_cap = grant.limits.get("maxOrderTotalVnd")
                if grant_cap:
                    suggested = min(suggested, int(grant_cap))
                draft["maxTotalVnd"] = suggested
            await self._save_draft(sid, draft)
            return await self._reply_draft_summary(sid, draft, grant, prefix=f"Đã chọn đích danh **{name}** ({money(price)}).")

        if action_type == "toggle_favorite":
            fav_obj = FavoriteCreator(
                creator_id=str(payload["creatorId"]),
                kind="shop" if payload.get("kind") == "shop" else "host",
                name=str(payload.get("name") or payload.get("shopName") or "Creator"),
                shop_id=str(payload.get("shopId") or payload["creatorId"]),
                shop_name=str(payload.get("shopName") or payload.get("name") or "Shop"),
            )
            added, updated_prefs = await self.toggle_favorite_creator(grant.account_id, fav_obj)
            verb = "Đã thêm" if added else "Đã bỏ"
            tail = "vào danh sách KOL/KOC yêu thích ⭐ — các phiên live của kênh này sẽ luôn được ưu tiên đề xuất!" if added else "khỏi danh sách yêu thích."
            return await self.append_message(
                sid, "assistant",
                f"{verb} **{fav_obj.name}** {tail} (hiện có {len(updated_prefs.favorite_creators)} kênh yêu thích).",
                actions=[
                    {"label": "🔴 Xem live của KOC yêu thích", "style": "primary", "actionType": "discover_lives", "payload": {"favoriteOnly": True}},
                    {"label": "⭐ Quản lý KOC yêu thích", "style": "ghost", "actionType": "discover_creators", "payload": {}},
                ],
            )

        if action_type == "set_budget":
            amount = int(payload.get("maxTotalVnd") or 0)
            if amount <= 0:
                return await self.append_message(sid, "assistant", "Ngân sách phải lớn hơn 0đ nhé.")
            grant_cap = grant.limits.get("maxOrderTotalVnd")
            if grant_cap is not None and amount > int(grant_cap):
                return await self.append_message(
                    sid, "assistant",
                    f"Ngân sách {money(amount)} vượt giới hạn kết nối hiện tại ({money(int(grant_cap))}). Bạn chọn mức ≤ {money(int(grant_cap))} nhé.",
                )
            draft["maxTotalVnd"] = amount
            await self._save_draft(sid, draft)
            return await self._reply_draft_summary(sid, draft, grant, prefix=f"Đã cập nhật giá tối đa **{money(amount)}** (gồm phí ship).")

        if action_type == "set_close_mode":
            mode = "auto_order" if payload.get("closeMode") == "auto_order" else "confirm_first"
            draft["closeMode"] = mode
            await self._save_draft(sid, draft)
            label = "Tự động đặt COD khi đạt" if mode == "auto_order" else "Hỏi bạn xác nhận trước khi đặt"
            return await self._reply_draft_summary(sid, draft, grant, prefix=f"Đã đổi cách chốt sang: **{label}**.")

        if action_type == "start_hunt":
            return await self._start_hunt_from_draft(session_row, draft, grant, client)

        if action_type == "reset_draft":
            await self._save_draft(sid, {})
            return await self.append_message(
                sid, "assistant", "Đã xoá bản nháp hiện tại. Bạn muốn tìm sản phẩm hay xem lịch live nào?",
                actions=[{"label": "🔴 Live đang phát & Lịch live", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )

        # ---- Actions on a running hunting task ----
        task_id = payload.get("taskId") or await self.resolve_active_task_id(grant.account_id, session_row.active_task_id)
        if action_type == "stop_task":
            stopped, _, msg = await self.stop_running_task(grant.account_id, task_id=task_id, session_id=sid)
            if stopped and msg is not None:
                return msg
            return await self.append_message(sid, "assistant", "Hiện không có task săn deal nào đang chạy.")

        if not task_id:
            return await self.append_message(sid, "assistant", "Hiện chưa có task săn deal nào đang chạy.")

        if action_type == "confirm_card":
            await self.runtime.submit_user_action(task_id, {"type": "USER_CONFIRMED", "card_id": payload.get("cardId")})
            return await self.append_message(sid, "assistant", "⏳ Đã nhận xác nhận của bạn, đang kiểm tra giá mới nhất và đặt đơn COD...", task_id=task_id)

        if action_type == "reject_card":
            await self.runtime.submit_user_action(task_id, {"type": "USER_REJECTED", "card_id": payload.get("cardId")})
            return await self.append_message(sid, "assistant", "Đã từ chối đề xuất này. Mình sẽ tiếp tục theo dõi live nếu có deal tốt hơn.", task_id=task_id)

        if action_type == "answer_prompt":
            max_total = payload.get("maxTotalVnd")
            if isinstance(max_total, int) and grant.limits.get("maxOrderTotalVnd") is not None:
                if max_total > int(grant.limits["maxOrderTotalVnd"]):
                    return await self.append_message(
                        sid, "assistant",
                        f"Không thể nâng ngân sách lên {money(max_total)} vì vượt giới hạn kết nối ({money(int(grant.limits['maxOrderTotalVnd']))}).",
                        task_id=task_id,
                    )
            action_payload: dict[str, Any] = {
                "type": "USER_ANSWERED",
                "question_id": payload.get("questionId"),
                "answer": str(payload.get("answer") or payload.get("choice") or "yes"),
                "choice": payload.get("choice"),
                "grant_permission": payload.get("grantPermission"),
                "live_product_id": payload.get("liveProductId"),
                "max_total_vnd": max_total,
            }
            await self.runtime.submit_user_action(task_id, action_payload)
            return await self.append_message(sid, "assistant", "👍 Đã tiếp nhận lựa chọn của bạn, Agent đang xử lý tiếp!", task_id=task_id)

        if action_type == "update_budget":
            new_budget = int(payload.get("maxTotalVnd") or 0)
            if new_budget <= 0:
                return await self.append_message(sid, "assistant", "Ngân sách mới chưa hợp lệ.")
            grant_cap = grant.limits.get("maxOrderTotalVnd")
            if grant_cap is not None and new_budget > int(grant_cap):
                return await self.append_message(
                    sid, "assistant",
                    f"Ngân sách {money(new_budget)} vượt giới hạn kết nối ({money(int(grant_cap))}).",
                    task_id=task_id,
                )
            await self.runtime.submit_user_action(task_id, {"type": "USER_UPDATE_TASK", "max_total_vnd": new_budget})
            return await self.append_message(sid, "assistant", f"⬆️ Đã nâng ngân sách task lên **{money(new_budget)}**, đang đánh giá lại giỏ live!", task_id=task_id)

        if action_type == "cancel_order":
            order_id = payload.get("orderId")
            if not order_id:
                return await self.append_message(sid, "assistant", "Không tìm thấy mã đơn cần huỷ.")
            if "order" not in grant.scopes:
                return await self.append_message(sid, "assistant", "Kết nối hiện tại không có quyền huỷ đơn.")
            await client.cancel_order(order_id, f"cancel:{order_id}", reason="Người dùng huỷ qua LiveHunt Chatbot")
            async with self.db.session.begin() as s:
                row = await s.get(Task, task_id)
                if row is not None:
                    row.status = "CANCELLED"
            await self._save_draft(sid, draft, active_task_id=None)
            return await self.append_message(sid, "assistant", "✅ Đã huỷ đơn hàng và hoàn kho thành công.", task_id=task_id)

        return await self.append_message(sid, "assistant", "Mình chưa hỗ trợ thao tác này. Bạn nhắn trực tiếp nhu cầu cho mình nhé!")

    # ---- Natural-Language Turn -------------------------------------------

    async def _handle_text(
        self,
        session_row: ChatSession,
        grant: Grant,
        client: Any,
        text: str,
    ) -> dict[str, Any]:
        sid = session_row.session_id
        prefs = await self.get_preferences(grant.account_id)
        draft = dict(session_row.draft or {})
        active_tid = await self.resolve_active_task_id(grant.account_id, session_row.active_task_id)
        active_state = await self._active_task_summary(active_tid)
        if active_state and active_state.get("status") in FINISHED:
            active_state = None
            active_tid = None

        intent = await self._classify_intent(text, session_row, active_state, prefs)

        if intent.intent == "stop_task":
            return await self._handle_action(session_row, grant, client, "stop_task", {"taskId": active_tid})

        if intent.intent == "confirm_card" and active_state and active_state.get("card"):
            return await self._handle_action(
                session_row, grant, client, "confirm_card",
                {"taskId": active_tid, "cardId": active_state["card"]["card_id"]},
            )

        if intent.intent == "reject_card" and active_state and active_state.get("card"):
            return await self._handle_action(
                session_row, grant, client, "reject_card",
                {"taskId": active_tid, "cardId": active_state["card"]["card_id"]},
            )

        if intent.intent in ("accept_approx", "reask_approx") and active_state and active_state.get("question_for_user"):
            uq = active_state["question_for_user"]
            return await self._handle_action(
                session_row, grant, client, "answer_prompt",
                {"taskId": active_tid, "questionId": uq["question_id"], "choice": "accept" if intent.intent == "accept_approx" else "reask"},
            )

        if intent.intent == "update_running_task" and active_state and intent.budget_vnd:
            return await self._handle_action(
                session_row, grant, client, "update_budget",
                {"taskId": active_tid, "maxTotalVnd": intent.budget_vnd},
            )

        if intent.intent == "start_hunt":
            return await self._start_hunt_from_draft(session_row, draft, grant, client)

        if intent.intent == "discover_lives":
            return await self._do_discover_lives(
                sid, client, prefs,
                status=intent.status_filter,
                q=intent.query,
                favorite_only=intent.favorite_only,
            )

        if intent.intent == "discover_creators":
            return await self._do_discover_creators(sid, client, prefs, q=intent.creator_query or intent.query)

        if intent.intent in ("favorite_add", "favorite_remove"):
            return await self._do_favorite_by_name(
                sid, grant.account_id, client, prefs,
                name_query=intent.creator_query or intent.query or text,
                add=(intent.intent == "favorite_add"),
            )

        if intent.intent in ("discover_products", "configure_or_hunt"):
            return await self._do_parse_and_recommend(session_row, grant, client, prefs, draft, text, intent)

        return await self.append_message(
            sid, "assistant",
            "Mình có thể giúp bạn: tìm sản phẩm đang bán trong live, xem lịch live sắp phát, lưu KOL/KOC yêu thích, hoặc săn deal đích danh và chốt đơn COD giúp bạn. Bạn muốn thử gì trước?",
            actions=[
                {"label": "🔴 Xem live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {}},
                {"label": "⭐ KOL/KOC yêu thích", "style": "ghost", "actionType": "discover_creators", "payload": {}},
            ],
        )

    async def _classify_intent(
        self,
        text: str,
        session_row: ChatSession,
        active_state: dict[str, Any] | None,
        prefs: BuyerPreferences,
    ) -> ChatTurnIntent:
        llm = self._get_llm()
        if llm is None:
            return _fallback_intent(text, active_state=active_state)
        ctx_summary = (
            f"Ngữ cảnh trang: liveId={(session_row.context or {}).get('liveId')}, shopId={(session_row.context or {}).get('shopId')}\n"
            f"Bản nháp hiện tại: {session_row.draft or {}}\n"
            f"Task đang chạy: {active_state.get('status') if active_state else 'không có'}\n"
            f"Số KOC yêu thích: {len(prefs.favorite_creators)}\n"
            f"Tin nhắn người mua: {text}"
        )
        res = await llm.json(CHAT_INTENT_PROMPT_ID, CHAT_INTENT_SYSTEM, ctx_summary, ChatTurnIntent)
        if res is None:
            return _fallback_intent(text, active_state=active_state)
        if res.budget_vnd is None:
            moneys = extract_money_amounts_vnd(text)
            if moneys:
                res = res.model_copy(update={"budget_vnd": moneys[0]})
        return res

    # ---- Discovery & Recommendation Helpers ------------------------------

    async def _do_discover_lives(
        self,
        session_id: str,
        client: Any,
        prefs: BuyerPreferences,
        *,
        status: str = "live,scheduled",
        shop_id: str | None = None,
        host_id: str | None = None,
        q: str | None = None,
        favorite_only: bool = False,
    ) -> dict[str, Any]:
        lives = await client.list_lives(status=status, shop_id=shop_id, host_id=host_id, q=q, limit=20)
        ranked = rank_lives(lives, prefs.favorite_creators, query=q, favorite_only=favorite_only)
        if not ranked:
            if favorite_only and not prefs.favorite_creators:
                return await self.append_message(
                    session_id, "assistant",
                    "Bạn chưa thêm KOL/KOC nào vào danh sách yêu thích. Xem danh sách các kênh đang hoạt động để chọn nhé!",
                    actions=[{"label": "⭐ Xem danh sách KOL/KOC", "style": "primary", "actionType": "discover_creators", "payload": {}}],
                )
            msg = "Hiện chưa có phiên live nào của KOL/KOC bạn yêu thích." if favorite_only else "Hiện chưa tìm thấy phiên live hoặc lịch phát nào phù hợp."
            return await self.append_message(
                session_id, "assistant", msg,
                actions=[{"label": "🔴 Xem tất cả live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}}],
            )

        cards = [_live_card(r.live, is_favorite=r.is_favorite_creator, reasons=r.match_reasons) for r in ranked[:6]]
        live_cnt = sum(1 for r in ranked if r.live.status == "live")
        sched_cnt = sum(1 for r in ranked if r.live.status == "scheduled")
        fav_cnt = sum(1 for r in ranked if r.is_favorite_creator)
        parts = []
        if live_cnt:
            parts.append(f"**{live_cnt} live đang phát**")
        if sched_cnt:
            parts.append(f"**{sched_cnt} lịch sắp phát**")
        fav_txt = f" (ưu tiên {fav_cnt} kênh yêu thích của bạn)" if fav_cnt else ""
        return await self.append_message(
            session_id, "assistant",
            f"Mình tìm thấy {' và '.join(parts)}{fav_txt}. Chọn **Xem sản phẩm** để xem giỏ live và chọn món muốn săn nhé:",
            cards=cards,
        )

    async def _do_discover_creators(
        self,
        session_id: str,
        client: Any,
        prefs: BuyerPreferences,
        *,
        q: str | None = None,
    ) -> dict[str, Any]:
        creators = await client.list_creators(q=q, limit=20)
        ranked = rank_creators(creators, prefs.favorite_creators, query=q)
        if not ranked:
            return await self.append_message(
                session_id, "assistant",
                "Chưa tìm thấy KOL/KOC hay shop nào khớp. Bạn thử bấm xem danh sách live nhé!",
                actions=[{"label": "🔴 Xem live đang phát", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )
        cards = [_creator_card(c, is_favorite=is_fav) for c, is_fav in ranked[:6]]
        return await self.append_message(
            session_id, "assistant",
            f"Danh sách KOL/KOC & Shop trên nền tảng (đang lưu **{len(prefs.favorite_creators)}** kênh yêu thích). Bấm **☆ Yêu thích** để cá nhân hoá đề xuất lịch live cho riêng bạn:",
            cards=cards,
        )

    async def _do_favorite_by_name(
        self,
        session_id: str,
        account_id: str,
        client: Any,
        prefs: BuyerPreferences,
        *,
        name_query: str,
        add: bool,
    ) -> dict[str, Any]:
        creators = await client.list_creators(q=name_query, limit=10)
        if not creators and not add:
            # Also allow removing directly from saved favorites
            low = name_query.lower()
            for fav in prefs.favorite_creators:
                if low in fav.name.lower() or low in fav.shop_name.lower():
                    await self.remove_favorite_creator(account_id, fav.creator_id)
                    return await self.append_message(session_id, "assistant", f"Đã bỏ **{fav.name}** khỏi danh sách KOL/KOC yêu thích.")
        if not creators:
            return await self.append_message(
                session_id, "assistant",
                f"Mình chưa tìm thấy KOL/KOC nào có tên “{name_query}”. Bạn xem danh sách kênh hiện có nhé:",
                actions=[{"label": "⭐ Danh sách KOL/KOC", "style": "primary", "actionType": "discover_creators", "payload": {}}],
            )
        top = creators[0]
        fav_obj = FavoriteCreator(
            creator_id=top.creator_id,
            kind=top.kind,
            name=top.name,
            shop_id=top.shop_id,
            shop_name=top.shop_name,
        )
        if add:
            already = any(f.creator_id == top.creator_id and f.kind == top.kind for f in prefs.favorite_creators)
            if not already:
                await self.toggle_favorite_creator(account_id, fav_obj)
            return await self.append_message(
                session_id, "assistant",
                f"⭐ Đã lưu **{top.name}** ({top.shop_name}) vào danh sách KOL/KOC yêu thích của bạn! Từ giờ mình sẽ ưu tiên báo lịch live và deal của kênh này trước.",
                cards=[_creator_card(top, is_favorite=True)],
            )
        await self.remove_favorite_creator(account_id, top.creator_id)
        return await self.append_message(session_id, "assistant", f"Đã bỏ **{top.name}** khỏi danh sách yêu thích.")

    async def _do_discover_products(
        self,
        session_id: str,
        client: Any,
        prefs: BuyerPreferences,
        *,
        query: str | None = None,
        max_total_vnd: int | None = None,
        live_id: str | None = None,
    ) -> dict[str, Any]:
        lives: list[Live] = []
        if live_id:
            try:
                lives.append(await client.get_live(live_id))
            except Exception:
                pass
        all_lives = await client.list_lives(status="live,scheduled", limit=15)
        seen = {lv.live_id for lv in lives}
        for lv in all_lives:
            if lv.live_id not in seen:
                lives.append(lv)

        recs = await recommend_products_in_lives(
            client, lives, prefs.favorite_creators,
            query=query, max_total_vnd=max_total_vnd,
        )
        if not recs:
            return await self.append_message(
                session_id, "assistant",
                "Chưa thấy sản phẩm nào khớp trong các live hiện tại. Bạn xem toàn bộ lịch live sắp phát để chọn kênh nhé:",
                actions=[{"label": "🔴 Xem tất cả live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )
        cards = [_product_card(r.item, r.live, is_favorite=r.is_favorite_creator, reasons=r.match_reasons) for r in recs[:6]]
        budget_txt = f" tầm ≤ {money(max_total_vnd)}" if max_total_vnd else ""
        q_txt = f" cho “{query}”" if query else ""
        return await self.append_message(
            session_id, "assistant",
            f"Mình gợi ý **{len(cards)} sản phẩm** phù hợp nhất{q_txt}{budget_txt} (ưu tiên kênh KOL/KOC yêu thích). Chọn **🎯 Săn đích danh** vào món bạn ưng nhé:",
            cards=cards,
        )

    async def _do_parse_and_recommend(
        self,
        session_row: ChatSession,
        grant: Grant,
        client: Any,
        prefs: BuyerPreferences,
        draft: dict[str, Any],
        text: str,
        intent: ChatTurnIntent,
    ) -> dict[str, Any]:
        sid = session_row.session_id
        parsed = await parse_request_flexible(self._get_llm(), text, intent.budget_vnd)

        # Merge new info into ongoing draft
        if parsed.product_query and not draft.get("targetLiveProductId"):
            draft["productQuery"] = parsed.product_query
        if parsed.category and not draft.get("targetLiveProductId"):
            draft["category"] = parsed.category
        if parsed.specs:
            existing_by_key = {s["key"]: s for s in (draft.get("specs") or [])}
            for s in parsed.specs:
                existing_by_key[s.key] = s.model_dump(mode="json", by_alias=True)
            draft["specs"] = list(existing_by_key.values())
        if parsed.soft:
            draft["soft"] = [s.model_dump(mode="json", by_alias=True) for s in parsed.soft]
        if parsed.custom_notes:
            draft["customNotes"] = list(dict.fromkeys([*(draft.get("customNotes") or []), *parsed.custom_notes]))
        if parsed.max_total_vnd:
            draft["maxTotalVnd"] = parsed.max_total_vnd
        if parsed.quantity:
            draft["quantity"] = parsed.quantity
        if intent.close_mode:
            draft["closeMode"] = intent.close_mode
        if not draft.get("liveId") and (session_row.context or {}).get("liveId"):
            draft["liveId"] = session_row.context["liveId"]
        draft["text"] = text
        await self._save_draft(sid, draft)

        # If buyer hasn't picked a specific product yet -> search & propose matching live products!
        if not draft.get("targetLiveProductId"):
            lives: list[Live] = []
            if draft.get("liveId"):
                try:
                    lives.append(await client.get_live(draft["liveId"]))
                except Exception:
                    pass
            try:
                all_lives = await client.list_lives(status="live,scheduled", limit=15)
            except Exception:
                all_lives = []
            seen = {lv.live_id for lv in lives}
            for lv in all_lives:
                if lv.live_id not in seen:
                    lives.append(lv)

            recs = await recommend_products_in_lives(
                client, lives, prefs.favorite_creators,
                query=draft.get("productQuery"), max_total_vnd=draft.get("maxTotalVnd"),
            )
            if recs:
                cards = [_product_card(r.item, r.live, is_favorite=r.is_favorite_creator, reasons=r.match_reasons) for r in recs[:5]]
                actions: list[dict[str, Any]] = []
                if draft.get("liveId") and draft.get("maxTotalVnd"):
                    actions.append({
                        "label": "🚀 Săn theo tiêu chí trong live này",
                        "style": "ghost",
                        "actionType": "start_hunt",
                        "payload": {},
                    })
                budget_part = f" (ngân sách ≤ {money(draft['maxTotalVnd'])})" if draft.get("maxTotalVnd") else ""
                return await self.append_message(
                    sid, "assistant",
                    f"Mình tìm thấy **{len(cards)} sản phẩm** khớp yêu cầu “{draft.get('productQuery')}”{budget_part}. Bạn chọn **🎯 Săn đích danh** một mẫu bên dưới để mình theo dõi chính xác nhất nhé:",
                    cards=cards,
                    actions=actions,
                )

            if not draft.get("liveId"):
                return await self.append_message(
                    sid, "assistant",
                    f"Mình đã ghi nhận yêu cầu “{draft.get('productQuery')}”, nhưng chưa thấy món nào khớp trong các live hiện tại. Bạn muốn xem danh sách live & lịch sắp phát không?",
                    actions=[{"label": "🔴 Xem live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {}}],
                )

        return await self._reply_draft_summary(sid, draft, grant, prefix="Mình đã cập nhật yêu cầu săn deal của bạn:")

    async def _reply_draft_summary(
        self,
        session_id: str,
        draft: dict[str, Any],
        grant: Grant,
        *,
        prefix: str,
    ) -> dict[str, Any]:
        budget = draft.get("maxTotalVnd")
        item_price = int(draft.get("itemPrice") or 0)
        actions: list[dict[str, Any]] = []

        if not budget:
            presets = [500_000, 1_000_000, 1_500_000, 2_000_000]
            if item_price > 0:
                presets = sorted({max(100_000, item_price - 100_000), item_price + 20_000, item_price + 100_000})
            for p in presets[:3]:
                actions.append({"label": f"≤ {money(p)}", "style": "ghost", "actionType": "set_budget", "payload": {"maxTotalVnd": p}})
            return await self.append_message(
                session_id, "assistant",
                f"{prefix} Bạn muốn đặt **giá tối đa** (gồm phí ship) là bao nhiêu?",
                cards=[_draft_card(draft)],
                actions=actions,
            )

        live_status = draft.get("liveStatus")
        start_label = "🗓️ Đặt lịch tự vào săn khi live phát" if live_status == "scheduled" else "🚀 Bắt đầu săn deal ngay"
        mode = draft.get("closeMode") or "confirm_first"
        alt_mode = "auto_order" if mode == "confirm_first" else "confirm_first"
        alt_label = "Đổi sang Tự đặt COD" if alt_mode == "auto_order" else "Đổi sang Hỏi trước khi đặt"

        actions = [
            {"label": start_label, "style": "primary", "actionType": "start_hunt", "payload": {}},
            {"label": alt_label, "style": "ghost", "actionType": "set_close_mode", "payload": {"closeMode": alt_mode}},
        ]
        if item_price > 0 and budget != item_price - 100_000 and item_price > 200_000:
            lower = item_price - 100_000
            actions.append({"label": f"Săn rẻ hơn ≤ {money(lower)}", "style": "ghost", "actionType": "set_budget", "payload": {"maxTotalVnd": lower}})
        actions.append({"label": "Chọn món khác", "style": "ghost", "actionType": "reset_draft", "payload": {}})

        return await self.append_message(
            session_id, "assistant",
            f"{prefix} Kiểm tra nhanh thông tin bên dưới (hoặc nhắn thêm điều kiện như “dung tích ≥ 5 lít, bảo hành 12 tháng”) rồi bấm bắt đầu nhé!",
            cards=[_draft_card(draft)],
            actions=actions,
        )

    async def _start_hunt_from_draft(
        self,
        session_row: ChatSession,
        draft: dict[str, Any],
        grant: Grant,
        client: Any,
    ) -> dict[str, Any]:
        sid = session_row.session_id
        live_id = draft.get("liveId") or (session_row.context or {}).get("liveId")
        if not live_id:
            return await self.append_message(
                sid, "assistant",
                "Bạn cần chọn một phiên live trước khi bắt đầu săn deal nhé!",
                actions=[{"label": "🔴 Chọn phiên live", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )
        max_total = draft.get("maxTotalVnd")
        if not isinstance(max_total, int) or max_total <= 0:
            return await self._reply_draft_summary(sid, draft, grant, prefix="Mình cần ngân sách tối đa trước khi bắt đầu:")

        grant_cap = grant.limits.get("maxOrderTotalVnd")
        if grant_cap is not None and max_total > int(grant_cap):
            return await self.append_message(
                sid, "assistant",
                f"Giá tối đa {money(max_total)} vượt giới hạn kết nối ({money(int(grant_cap))}). Bạn giảm ngân sách xuống ≤ {money(int(grant_cap))} nhé.",
            )

        live = await client.get_live(live_id)
        if live.status == "ended":
            return await self.append_message(
                sid, "assistant",
                f"Phiên live **{live.title}** đã kết thúc rồi. Bạn chọn phiên live khác đang phát hoặc sắp phát nhé!",
                actions=[{"label": "🔴 Xem live khác", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )

        close_mode = draft.get("closeMode") or "confirm_first"
        perms = Permissions(
            ask_seller="live.comment" in grant.scopes,
            add_to_cart="cart.write" in grant.scopes,
            place_order="order" in grant.scopes,
            claim_voucher="voucher.claim" in grant.scopes,
        )
        if close_mode == "auto_order" and not perms.place_order:
            close_mode = "confirm_first"

        specs = [SpecConstraint.model_validate(s) for s in (draft.get("specs") or [])]
        soft = [SpecConstraint.model_validate(s) for s in (draft.get("soft") or [])]
        query = (draft.get("productQuery") or draft.get("targetProductName") or "sản phẩm").strip()

        task = ShoppingTask(
            task_id=f"task_{uuid.uuid4().hex}",
            live_id=live.live_id,
            shop_id=live.shop_id,
            product=ProductQuery(
                query=query,
                category=draft.get("category"),
                target_live_product_id=draft.get("targetLiveProductId"),
                target_product_id=draft.get("targetProductId"),
            ),
            hard=HardConstraints(max_total_vnd=max_total, specs=specs),
            soft=soft,
            quantity=int(draft.get("quantity") or 1),
            close_mode=close_mode,
            permissions=perms,
            interactive_mode=True,
        )
        stored = task.model_dump(mode="json", by_alias=True) | {
            "clarifications": [],
            "liveUrl": f"/live/{live.live_id}",
            "text": draft.get("text") or query,
        }
        initial_status = "SCHEDULED" if live.status == "scheduled" else "WATCHING"

        # Enforce 1 running task per account cleanly
        async with self.db.session() as s:
            active_rows = (
                await s.execute(
                    select(Task, Grant.account_id)
                    .join(Grant, Grant.id == Task.grant_id)
                    .where(Task.status.not_in(NOT_RUNNING))
                )
            ).all()
        for other, acc_id in active_rows:
            if acc_id != grant.account_id:
                continue
            st = await self.runtime.get_state(other.task_id)
            if st is not None and st.get("status") not in NOT_RUNNING:
                return await self.append_message(
                    sid, "assistant",
                    "Tài khoản đang có một phiên săn deal đang chạy. Bạn muốn dừng phiên cũ trước để săn món mới không?",
                    actions=[{"label": "⏹️ Dừng phiên đang chạy", "style": "ghost", "actionType": "stop_task", "payload": {"taskId": other.task_id}}],
                )

        async with self.db.session.begin() as s:
            s.add(Task(task_id=task.task_id, grant_id=grant.id, task=stored, status=initial_status))

        try:
            await self.runtime.start(task, grant.id, None)
        except ApiError as err:
            async with self.db.session.begin() as s:
                row = await s.get(Task, task.task_id)
                if row is not None:
                    row.status = "ENDED"
            return await self.append_message(sid, "assistant", f"Chưa thể bắt đầu săn deal: {err.message}")

        await self._save_draft(sid, draft, active_task_id=task.task_id)
        target_label = draft.get("targetProductName") or query
        if live.status == "scheduled":
            when = _fmt_time_vn(live.scheduled_start_time) or "khi lên sóng"
            msg = f"🗓️ Đã đặt lịch săn **{target_label}** (≤ {money(max_total)}) trong live **{live.title}** ({when}). Ngay khi live bắt đầu, mình sẽ tự động vào nghe và báo bạn ngay tại đây!"
        else:
            msg = f"🚀 Đã vào live **{live.title}** để săn **{target_label}** (tối đa **{money(max_total)}**)! Mình sẽ nghe người bán, hỏi thông số còn thiếu và cập nhật trực tiếp tại đây."
        return await self.append_message(
            sid, "assistant", msg,
            task_id=task.task_id,
            actions=[
                {"label": "Mở phòng live", "style": "link", "actionType": "navigate", "payload": {"path": f"/live/{live.live_id}"}},
                {"label": "⏹️ Dừng săn", "style": "ghost", "actionType": "stop_task", "payload": {"taskId": task.task_id}},
            ],
        )
