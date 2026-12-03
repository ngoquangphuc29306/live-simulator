"""Layer-1 Conversational Orchestrator for LiveHunt Chatbot.

Coordinates discovery (active/upcoming lives, live products, KOL/KOC creators),
buyer personalization (favorite creators stored in agent-db), multi-turn draft refinement,
and closed-loop interaction with Layer-2 LangGraph hunting workers.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from livedeal.console_api import (
    ApiError,
    FINISHED,
    NON_CANCELLABLE_ORDER_STATUSES,
    NOT_RUNNING,
    SCOPE_FOR,
    condition_label,
    evidence_line,
    money,
    note,
)
from livedeal.attribute_registry import ATTRIBUTES
from livedeal.constraints import _words
from livedeal.db import BuyerPreference, ChatMessage, ChatSession, Database, Grant, LearnedOrder, Task, account_task
from livedeal.llm import KNOWN_SPEC_KEYS, LlmProtocol, _REQUIREMENT_RULE, _format_categories_hint, parse_request_flexible
from livedeal.money import (PRICE_CLARIFICATION, clean_price_artifacts, extract_money_amounts_vnd, parse_price_bounds,
                            price_limits)
from livedeal.buyer_context import authorize_context, grounded_candidates, product_requirements, spec_grounded
from livedeal.models import (
    CandidateBuyerFact,
    BuyerPreferences,
    CartItem,
    Creator,
    FavoriteCreator,
    HardConstraints,
    Live,
    Limits,
    PaymentDelegation,
    Permissions,
    ProductQuery,
    ShoppingTask,
    SpecConstraint,
)
from livedeal.platform_client import PlatformError
from livedeal.recommender import is_favorite_live, rank_creators, rank_lives, recommend_products_in_lives

log = logging.getLogger(__name__)

CHAT_INTENT_PROMPT_ID = "chat_intent_v1"

_CHAT_INTENT_SYSTEM_BASE = f"""Bạn là bộ hiểu yêu cầu người mua của trợ lý săn deal livestream Mo:Live.
Từ tin nhắn tiếng Việt tự nhiên và ngữ cảnh hiện tại, hãy trả về MỘT hành động đề xuất có cấu trúc (JSON) để hệ thống kiểm tra tính hợp lệ và quyền trước khi thực thi.

Các hành động (intent) hợp lệ:
- "discover_lives": hỏi danh sách live đang phát, lịch live sắp diễn ra, hoặc hỏi KOC/KOL mình thích có live không.
- "discover_creators": hỏi danh sách KOL/KOC/shop nổi bật hoặc xem danh sách KOC yêu thích.
- "discover_products": hỏi tìm / gợi ý sản phẩm đang bán trong live (vd "tìm nồi chiên dưới 1,5tr", "có son môi không", "đề xuất áo khoác").
- "favorite_add": muốn thêm/theo dõi một KOL/KOC/shop vào danh sách yêu thích (ghi tên vào creator_query).
- "favorite_remove": muốn bỏ thích một KOL/KOC/shop (ghi tên vào creator_query).
- "update_preferences": muốn lưu/cập nhật sở thích cá nhân dài hạn để Agent nhớ cho các lần sau (vd "nhớ giúp mình hay mặc size M, ngân sách tầm 1 triệu, thích đồ gia dụng, ưu tiên Ví MoMo").
- "view_preferences": muốn xem hồ sơ mua sắm / sở thích cá nhân Agent đang nhớ về mình.
- "configure_or_hunt": muốn săn một món cụ thể / bổ sung ngân sách, thông số, số lượng, chế độ chốt đơn cho bản nháp đang thảo luận.
- "start_hunt": xác nhận bắt đầu chạy săn deal ngay ("ok săn đi", "bắt đầu đi", "triển thôi").
- "update_running_task": đang có task chạy và người dùng muốn nâng/đổi ngân sách hoặc đổi chế độ ("nâng lên 1,7 triệu đi").
- "confirm_card": đồng ý chốt/đặt đơn trên thẻ xác nhận đang chờ ("chốt đi", "đặt đi", "xác nhận").
- "reject_card": từ chối thẻ xác nhận đang chờ ("thôi bỏ qua", "từ chối", "không mua mẫu này").
- "accept_approx": chấp nhận thông số ước lượng người bán vừa nói ("chấp nhận đi", "ok tầm đó được").
- "reask_approx": muốn agent hỏi lại shop cho chắc chắn ("hỏi lại cho chắc đi").
- "stop_task": dừng/ngưng/huỷ/tắt task săn deal đang chạy ("ngưng task", "dừng lại", "tắt săn").
- "help": chào hỏi, hỏi cách dùng, hoặc câu chưa rõ ý.

Quy tắc:
- product_objectives: liệt kê các loại món khác nhau người mua muốn mua đồng thời, không tách số lượng hay các mẫu thay thế. new_mission=true khi đổi sang mục tiêu mua mới, không phải chỉnh yêu cầu của cùng món. Giá và ngân sách không phải thông số sản phẩm.
- Với discover_products / configure_or_hunt: trích buyer_facts có quote nguyên văn, phân biệt explicit/inferred, điều kiện cứng chưa hỗ trợ vào unresolved_requirements. Trích query (tên món ngắn gọn, giữ mã model nếu có), category (mở, chấp nhận mọi loại sản phẩm), specs/soft (chỉ dùng key thuộc {", ".join(sorted(KNOWN_SPEC_KEYS))} với op thuộc ">=", "<=", ">", "<", "==", "in"), custom_notes (yêu cầu ngoài các key trên), quantity, budget_vnd (số nguyên VND), close_mode.
- close_mode="auto_order" khi người mua nhờ tự đặt / tự chốt đơn; "confirm_first" khi muốn được hỏi trước. preferred_payment_method theo phương thức người mua nêu. {_REQUIREMENT_RULE}
- Đặt favorite_only=true nếu người dùng chỉ hỏi về KOL/KOC yêu thích / đang theo dõi của họ.
- Đặt status_filter="scheduled" nếu chỉ hỏi lịch sắp tới; "live" nếu chỉ hỏi đang phát; "live,scheduled" nếu hỏi cả hai; "live" nếu hỏi chung."""


def _build_chat_intent_system(available_categories: list[Any] | None = None) -> str:
    return f"{_CHAT_INTENT_SYSTEM_BASE}\n{_format_categories_hint(available_categories)}"


def _clean_draft_prices(draft: dict) -> None:
    # Use the original buyer text to recover strict/unit semantics before replacing an old ceiling.
    stored = draft.get("maxTotalVnd")
    total, unit = price_limits(draft.get("text") or "", stored)
    if "priceLimitsNormalized" not in draft and stored and total == stored - 1:
        draft["maxTotalVnd"] = total
    if stored is not None or unit is not None:
        draft["priceLimitsNormalized"] = True
    if unit is not None:
        draft.setdefault("maxUnitPriceVnd", unit)
    _, notes, unresolved = clean_price_artifacts([], draft.get("customNotes") or [],
        draft.get("unresolvedRequirements") or [], draft.get("maxTotalVnd"), draft.get("maxUnitPriceVnd"))
    if "customNotes" in draft:
        draft["customNotes"] = notes
    if "unresolvedRequirements" in draft:
        draft["unresolvedRequirements"] = unresolved


def _draft_signature(draft: dict) -> str:
    encoded = json.dumps(draft, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class ChatTurnIntent(BaseModel):
    buyer_facts: list[CandidateBuyerFact] = Field(default_factory=list, max_length=16, description=(
        "Extract short, independently meaningful verbatim shopping preferences and uses from the current "
        "buyer message only, including free-form requirements. Mark safe explicit fragments shopping_context=true. "
        "Exclude amounts, identity, personal circumstances and contact information; do not copy the full request."
    ))
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=16)
    intent: Literal[
        "discover_lives",
        "discover_creators",
        "discover_products",
        "favorite_add",
        "favorite_remove",
        "update_preferences",
        "view_preferences",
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
    category: str | None = None
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    custom_notes: list[str] = Field(default_factory=list)
    quantity: int | None = None
    creator_query: str | None = None
    favorite_only: bool = False
    status_filter: Literal["live", "scheduled", "live,scheduled"] = "live"
    budget_vnd: int | None = None
    product_objectives: list[str] = Field(default_factory=list, max_length=12)
    new_mission: bool = False
    close_mode: Literal["auto_order", "confirm_first"] | None = None
    preferred_categories: list[str] = Field(default_factory=list)
    preferred_payment_method: Literal["COD", "MoMo"] | None = None
    preferred_specs: dict[str, Any] = Field(default_factory=dict)
    style_notes: list[str] = Field(default_factory=list)


def validate_chat_action(
    proposal: ChatTurnIntent,
    *,
    active_state: dict[str, Any] | None,
    active_task_id: str | None,
    grant: Grant,
    text: str = "",
) -> tuple[bool, str | None, ChatTurnIntent]:
    """Deterministic code validation & authorization check before executing any LLM-proposed chat action."""
    scopes = set(grant.scopes or [])
    grant_cap = grant.limits.get("maxOrderTotalVnd") if isinstance(grant.limits, dict) else None

    objectives = list(dict.fromkeys(x.strip() for x in proposal.product_objectives if x.strip()))
    if proposal.intent in ("discover_products", "configure_or_hunt", "start_hunt") and len(objectives) > 1:
        return False, "Mỗi nhiệm vụ chỉ săn một loại sản phẩm. Bạn muốn săn món nào trước: " + ", ".join(objectives) + "?", proposal

    if proposal.intent == "confirm_card":
        if not active_state or not active_state.get("card") or not active_task_id:
            return False, "Hiện chưa có thẻ xác nhận nào đang chờ chốt đơn.", proposal
        if "order" not in scopes:
            return False, "Kết nối hiện tại chưa có quyền đặt đơn (`order`), bạn hãy cấp quyền trước nhé.", proposal
        return True, None, proposal

    if proposal.intent == "reject_card":
        if not active_state or not active_state.get("card") or not active_task_id:
            return False, "Hiện chưa có thẻ xác nhận nào đang chờ để từ chối.", proposal
        return True, None, proposal

    if proposal.intent in ("accept_approx", "reask_approx"):
        uq = (active_state or {}).get("question_for_user") or {}
        if not active_task_id or uq.get("reason_code") != "CONFIRM_APPROX_FACT":
            return False, "Hiện chưa có thông số ước lượng nào đang chờ bạn xác nhận.", proposal
        return True, None, proposal

    if proposal.intent == "update_running_task":
        if not active_state or not active_task_id:
            return False, "Hiện chưa có phiên săn deal nào đang chạy để cập nhật ngân sách.", proposal
        if text:
            proposal = proposal.model_copy(update={"budget_vnd": parse_price_bounds(text).total})
        if not isinstance(proposal.budget_vnd, int) or proposal.budget_vnd <= 0:
            return False, "Bạn nêu rõ mức ngân sách tối đa mới (vd “nâng lên 1,7 triệu”) giúp mình nhé.", proposal
        if grant_cap is not None and proposal.budget_vnd > int(grant_cap):
            return False, f"Ngân sách {money(proposal.budget_vnd)} vượt giới hạn kết nối ({money(int(grant_cap))}).", proposal
        return True, None, proposal

    if proposal.intent in ("discover_products", "configure_or_hunt"):
        valid_specs: list[SpecConstraint] = []
        bounds = parse_price_bounds(text)
        total, unit = bounds.total, bounds.unit
        specs, notes, unresolved = clean_price_artifacts(proposal.specs, proposal.custom_notes,
                                                        proposal.unresolved_requirements, total, unit)
        for s in specs:
            if s.key in KNOWN_SPEC_KEYS:
                if not text or spec_grounded(s, text):
                    valid_specs.append(s)
            else:
                notes.append(f"{s.key} {s.op} {s.value}")
        notes = product_requirements(notes, text, proposal.query or "")
        unresolved = product_requirements(unresolved, text, proposal.query or "")
        valid_soft = [s for s in proposal.soft if s.key in KNOWN_SPEC_KEYS]
        qty = proposal.quantity if (proposal.quantity and proposal.quantity >= 1) else None
        sanitized = proposal.model_copy(
            update={
                "category": (proposal.category or "").strip() or None,
                "specs": valid_specs,
                "soft": valid_soft,
                "unresolved_requirements": [*bounds.clarifications, *unresolved],
                "custom_notes": list(dict.fromkeys(notes)),
                "quantity": qty,
                "budget_vnd": total,
            }
        )
        return True, None, sanitized

    return True, None, proposal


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
                "payload": {"status": "scheduled", "hostId": creator.creator_id if creator.kind == "host" else None, "shopId": creator.shop_id},
            },
        ],
    }


_PREF_CATEGORY_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Gia dụng", ("gia dụng", "gia dung", "nhà bếp", "nha bep", "nồi chiên", "noi chien", "máy xay", "điện gia dụng")),
    ("Thời trang", ("thời trang", "thoi trang", "quần áo", "quan ao", "áo khoác", "giày dép", "váy")),
    ("Mỹ phẩm", ("mỹ phẩm", "my pham", "làm đẹp", "lam dep", "skincare", "son môi", "chăm sóc da")),
    ("Công nghệ", ("công nghệ", "cong nghe", "điện tử", "dien tu", "tai nghe", "phụ kiện", "điện thoại")),
    ("Mẹ và bé", ("mẹ và bé", "me va be", "tã sữa", "đồ trẻ em")),
    ("Thực phẩm", ("thực phẩm", "thuc pham", "đồ ăn", "ăn vặt", "đồ uống")),
)

_APPAREL_HINTS = ("áo", "ao ", "quần", "quan ", "váy", "vay", "đầm", "dam", "giày", "giay", "dép", "dep", "thời trang", "fashion", "hoodie", "jacket", "sneaker")
_APPLIANCE_HINTS = ("nồi", "noi", "máy xay", "may xay", "ấm", "bình", "lò", "gia dụng", "air_fryer", "kitchen", "appliance")
_COLOR_SPEC_HINTS = (*_APPAREL_HINTS, *_APPLIANCE_HINTS, "túi", "tui", "tai nghe", "điện thoại", "son", "kính")


def _extract_preference_patch(text: str) -> dict[str, Any]:
    """Deterministic parser extracting durable buyer profile preferences from natural Vietnamese text."""
    low = text.strip().lower()
    patch: dict[str, Any] = {}

    cats: list[str] = []
    for label, kws in _PREF_CATEGORY_MAP:
        if any(k in low for k in kws):
            cats.append(label)
    if cats:
        patch["preferred_categories"] = cats

    moneys = extract_money_amounts_vnd(text)
    if moneys:
        patch["default_max_total_vnd"] = moneys[0]

    if any(k in low for k in ("ví momo", "vi momo", "qua momo", "dùng momo", "dung momo", "ưu tiên momo", "uu tien momo", "thanh toán momo", "momo")):
        patch["preferred_payment_method"] = "MoMo"
    elif any(k in low for k in ("cod", "nhận hàng", "nhan hang", "tiền mặt", "tien mat")):
        patch["preferred_payment_method"] = "COD"

    if any(k in low for k in ("tự động đặt", "tu dong dat", "tự đặt", "tu dat", "auto_order", "auto order")):
        patch["default_close_mode"] = "auto_order"
    elif any(k in low for k in ("hỏi trước", "hoi truoc", "xác nhận trước", "xac nhan truoc", "confirm_first")):
        patch["default_close_mode"] = "confirm_first"

    specs: dict[str, Any] = {}
    m_size = re.search(r"\b(?:size|cỡ|co)\s*[:=]?\s*(xxl|xl|xs|[sml]|\d{2})\b", low)
    if m_size:
        raw_sz = m_size.group(1)
        specs["size"] = raw_sz.upper() if raw_sz.isalpha() else raw_sz
    m_color = re.search(r"\bmàu\s+(đen|trắng|be|xám|xanh\s*dương|xanh\s*lá|xanh|đỏ|hồng|nâu|vàng|tím|kem)\b", low)
    if m_color:
        specs["color"] = m_color.group(1).strip()
    m_cap = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:lít|lit|l\b)", low)
    if m_cap:
        val = float(m_cap.group(1).replace(",", "."))
        specs["capacity_liter"] = int(val) if val.is_integer() else val
    m_war = re.search(r"bảo hành\s*(?:từ|>=|ít nhất)?\s*(\d+)\s*tháng", low)
    if m_war:
        specs["warranty_months"] = int(m_war.group(1))
    if specs:
        patch["preferred_specs"] = specs

    return patch


def _requested_close_mode(text: str) -> str | None:
    """How the buyer asked this mission to close; a negated request ("đừng tự đặt") names neither."""
    words = " ".join(_words(text))
    found = {mode for mode, pattern in (
        ("auto_order", r"(?:tu dong|tu)\s+(?:dat|chot|mua)|auto order"),
        ("confirm_first", r"(?:hoi|xac nhan)\s+(?:minh |toi |em |lai )?truoc|confirm first"),
    ) for m in re.finditer(pattern, words)
        if not re.search(r"\b(?:khong|dung|chua|chang|dung co)\s+(?:\w+\s+)?$", words[:m.start()])}
    return found.pop() if len(found) == 1 else None


def _needs_choice_confirmation(text: str, extracted: dict[str, Any], intent: ChatTurnIntent) -> bool:
    payment = extracted.get("preferred_payment_method")
    closing = extracted.get("default_close_mode")
    if (intent.close_mode and intent.close_mode != closing
            or intent.preferred_payment_method and intent.preferred_payment_method != payment):
        return True
    if not (payment or closing):
        return False
    words = " ".join(_words(text))
    negation_or_alternative = re.search(r"\b(khong|chua|chang|huy|tat|hoac|hay la)\b", words)
    both_payments = "momo" in words and re.search(r"\b(cod|tien mat|nhan hang)\b", words)
    both_modes = (re.search(r"\b(tu dong dat|tu dat|auto order)\b", words)
                  and re.search(r"\b(hoi truoc|xac nhan truoc|confirm first)\b", words))
    return bool(negation_or_alternative or "đừng" in text.casefold() or "?" in text or both_payments or both_modes)


def _spec_pref_label(key: str, val: Any) -> str:
    if key == "size":
        return f"Size {val}"
    if key == "color":
        return f"Màu {val}"
    if key == "capacity_liter":
        return f"Dung tích ≥ {val:g}L" if isinstance(val, (int, float)) else f"Dung tích {val}"
    if key == "warranty_months":
        return f"Bảo hành ≥ {val} tháng"
    if key == "power_w":
        return f"Công suất ≥ {val}W"
    if key == "storage_gb":
        return f"Bộ nhớ ≥ {val}GB"
    if key == "weight_kg":
        return f"Cân nặng ≤ {val}kg"
    return f"{key}: {val}"


def _applicable_profile_specs(
    prefs: BuyerPreferences,
    query: str | None,
    category: str | None,
    existing_keys: set[str],
) -> tuple[list[SpecConstraint], list[str]]:
    """Returns category-safe SpecConstraints derived from saved buyer profile (never applies apparel size to appliances)."""
    if not prefs.preferred_specs:
        return [], []
    hay = f"{query or ''} {category or ''}".lower()
    out: list[SpecConstraint] = []
    notes: list[str] = []

    if "size" in prefs.preferred_specs and "size" not in existing_keys and any(h in hay for h in _APPAREL_HINTS):
        val = str(prefs.preferred_specs["size"]).strip()
        if val:
            out.append(SpecConstraint(key="size", op="==", value=val))
            notes.append(f"size {val}")

    if "capacity_liter" in prefs.preferred_specs and "capacity_liter" not in existing_keys and any(h in hay for h in _APPLIANCE_HINTS):
        raw = prefs.preferred_specs["capacity_liter"]
        if isinstance(raw, (int, float)) and raw > 0:
            out.append(SpecConstraint(key="capacity_liter", op=">=", value=raw))
            notes.append(f"dung tích ≥ {raw:g}L")

    if "warranty_months" in prefs.preferred_specs and "warranty_months" not in existing_keys and any(h in hay for h in (*_APPLIANCE_HINTS, "tai nghe", "điện thoại", "công nghệ", "máy")):
        raw = prefs.preferred_specs["warranty_months"]
        if isinstance(raw, (int, float)) and raw > 0:
            out.append(SpecConstraint(key="warranty_months", op=">=", value=raw))
            notes.append(f"bảo hành ≥ {int(raw)} tháng")

    if "color" in prefs.preferred_specs and "color" not in existing_keys and any(h in hay for h in _COLOR_SPEC_HINTS):
        val = str(prefs.preferred_specs["color"]).strip()
        if val:
            out.append(SpecConstraint(key="color", op="==", value=val))
            notes.append(f"màu {val}")

    return out, notes


def _build_profile_suggestion_action(
    prefs: BuyerPreferences,
    draft: dict[str, Any],
    grant: Grant,
) -> dict[str, Any] | None:
    """Builds an opt-in 1-click suggestion button from saved BuyerPreferences without mutating draft."""
    payload: dict[str, Any] = {}
    parts: list[str] = []

    if not draft.get("maxTotalVnd") and prefs.default_max_total_vnd:
        cap = grant.limits.get("maxOrderTotalVnd") if isinstance(grant.limits, dict) else None
        pref_budget = min(prefs.default_max_total_vnd, int(cap)) if cap else prefs.default_max_total_vnd
        if pref_budget > 0:
            payload["maxTotalVnd"] = pref_budget
            parts.append(f"≤ {money(pref_budget)}")

    existing_spec_keys = {str(s.get("key")) for s in (draft.get("specs") or []) if isinstance(s, dict)}
    pref_specs, spec_notes = _applicable_profile_specs(
        prefs,
        draft.get("productQuery") or draft.get("targetProductName"),
        draft.get("category"),
        existing_spec_keys,
    )
    if pref_specs:
        payload["specs"] = [s.model_dump(mode="json", by_alias=True) for s in pref_specs]
        parts.extend(spec_notes)

    if not draft.get("closeMode") and prefs.default_close_mode == "auto_order":
        payload["closeMode"] = "auto_order"
        parts.append("tự đặt COD")

    if not payload:
        return None

    return {
        "label": f"Áp dụng gu đã lưu ({', '.join(parts)})",
        "style": "ghost",
        "actionType": "apply_profile_defaults",
        "payload": payload,
    }


def _profile_card(prefs: BuyerPreferences) -> dict[str, Any]:
    spec_labels = [_spec_pref_label(k, v) for k, v in (prefs.preferred_specs or {}).items() if v not in (None, "")]
    stats = prefs.learned_stats or {}
    return {
        "type": "profile_card",
        "preferredCategories": list(prefs.preferred_categories or []),
        "defaultMaxTotalVnd": prefs.default_max_total_vnd,
        "preferredPaymentMethod": prefs.preferred_payment_method,
        "defaultCloseMode": prefs.default_close_mode,
        "specLabels": spec_labels,
        "favoriteCount": len(prefs.favorite_creators or []),
        "totalOrders": int(stats.get("totalOrders") or 0),
        "avgOrderVnd": stats.get("avgOrderVnd"),
        "actions": [
            {
                "label": "Gợi ý deal hợp gu",
                "style": "primary",
                "actionType": "discover_products",
                "payload": {},
            },
            {"label": "Xem live phù hợp", "style": "ghost", "actionType": "discover_lives", "payload": {}},
        ],
    }


def _draft_card(draft: dict[str, Any]) -> dict[str, Any]:
    specs = draft.get("specs") or []
    spec_labels = [condition_label(s) for s in specs]
    if draft.get("maxUnitPriceVnd") is not None:
        spec_labels.append(f"Đơn giá tối đa {money(draft['maxUnitPriceVnd'])}")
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
            # Safety lock: fallback regex MUST NEVER confirm an order from free text
            # (negated phrases like "Tôi chưa xác nhận" or "Đừng chốt đơn" could otherwise trigger USER_CONFIRMED).
            # Require clicking the card button when LLM is unavailable; only honor explicit rejection phrases.
            if any(w in low for w in ("từ chối", "không mua", "đừng mua", "bỏ qua", "reject")):
                return ChatTurnIntent(intent="reject_card")
            return ChatTurnIntent(intent="help")
        if status == "ASKING_USER":
            uq_reason = (active_state.get("question_for_user") or {}).get("reason_code")
            if uq_reason == "CONFIRM_APPROX_FACT":
                # Safety lock: fallback regex MUST NEVER accept an approximate spec from free text
                # (e.g. "Tôi không đồng ý" contains "đồng ý"). Require clicking the button on the card.
                if any(w in low for w in ("hỏi lại", "chắc chắn", "không đồng ý", "chưa đồng ý", "không chấp nhận")):
                    return ChatTurnIntent(intent="reask_approx")
                return ChatTurnIntent(intent="help")
        if budget and any(w in low for w in ("nâng", "tăng", "sửa ngân sách", "đổi ngân sách", "lên")):
            return ChatTurnIntent(intent="update_running_task", budget_vnd=budget)

    if any(w in low for w in ("bắt đầu săn", "săn đi", "chạy đi", "triển đi", "ok săn")):
        return ChatTurnIntent(intent="start_hunt")

    if any(w in low for w in ("xem hồ sơ", "hồ sơ của", "sở thích của", "gu mua sắm của", "bạn nhớ gì", "agent nhớ gì")):
        return ChatTurnIntent(intent="view_preferences")

    pref_cues = (
        "nhớ giúp", "ghi nhớ", "lưu sở thích", "cập nhật hồ sơ", "lưu hồ sơ",
        "mình hay mặc", "tôi hay mặc", "em hay mặc", "mình mặc size", "tôi mặc size",
        "ưu tiên thanh toán", "ưu tiên ví momo", "mặc định ví momo", "mặc định cod",
        "ngân sách mặc định", "gu của mình", "gu của tôi", "thích mua đồ", "quan tâm ngành",
    )
    if any(w in low for w in pref_cues):
        patch = _extract_preference_patch(text)
        if patch:
            return ChatTurnIntent(
                intent="update_preferences",
                preferred_categories=patch.get("preferred_categories") or [],
                budget_vnd=patch.get("default_max_total_vnd"),
                preferred_payment_method=patch.get("preferred_payment_method"),
                close_mode=patch.get("default_close_mode"),
                preferred_specs=patch.get("preferred_specs") or {},
            )

    if any(w in low for w in ("bỏ thích", "bỏ theo dõi", "xóa koc", "xoá koc", "xóa kol", "xoá kol")):
        cleaned = re.sub(r"(?:bỏ thích|bỏ theo dõi|xóa|xoá|koc|kol|shop)", "", low).strip()
        return ChatTurnIntent(intent="favorite_remove", creator_query=cleaned or None)

    asks_schedule = any(w in low for w in ("lịch", "sắp"))
    discovery_status: Literal["live", "scheduled", "live,scheduled"] = "live"
    if asks_schedule:
        discovery_status = "live,scheduled" if "đang" in low else "scheduled"

    if any(w in low for w in ("yêu thích", "theo dõi", "thích koc", "thích kol", "thích shop", "koc của tôi", "kol của tôi", "danh sách koc", "danh sách kol")):
        if any(w in low for w in ("lịch", "live", "đang phát", "sắp")):
            return ChatTurnIntent(intent="discover_lives", favorite_only=True, status_filter=discovery_status)
        if any(w in low for w in ("thêm ", "thích ", "theo dõi ", "lưu ")) and not any(w in low for w in ("của tôi", "danh sách", "xem ")):
            cleaned = re.sub(r"(?:mình|tôi|muốn|thêm|lưu|thích|yêu thích|theo dõi|koc|kol|shop|vào danh sách)", "", low).strip()
            if cleaned:
                return ChatTurnIntent(intent="favorite_add", creator_query=cleaned)
        return ChatTurnIntent(intent="discover_creators")

    is_product_search = any(w in low for w in ("tìm ", "săn ", "mua ", "muốn mua")) and not any(
        w in low for w in ("tìm live", "tìm lịch", "tìm phòng", "xem live")
    )
    if not is_product_search and any(w in low for w in ("lịch live", "sắp live", "sắp phát", "đang live", "live đang phát", "phiên live", "có live nào", "xem live")):
        return ChatTurnIntent(intent="discover_lives", status_filter=discovery_status)

    if any(w in low for w in ("kol", "koc", "người bán nổi bật", "shop nào")):
        return ChatTurnIntent(intent="discover_creators")

    if any(w in low for w in ("tìm", "gợi ý", "đề xuất", "muốn mua", "săn", "mua ", "cần ")) or budget is not None:
        return ChatTurnIntent(intent="configure_or_hunt" if "săn" in low else "discover_products",
                              query=text.strip(), budget_vnd=budget)

    return ChatTurnIntent(intent="help")


def build_payment_outcome_message(task_dict: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any] | None:
    """Formats a terminal non-success MoMo (demo) payment outcome cleanly (never claims order success)."""
    st = str(outcome.get("status") or "").upper()
    if st not in ("FAILED", "EXPIRED", "CANCELLED"):
        return None
    op_id = str(outcome.get("operation_id") or "")
    task_id = task_dict.get("taskId")
    text_by_status = {
        "FAILED": "❌ Thanh toán Ví MoMo thất bại | chưa tạo đơn hàng và chưa thu tiền. Bạn có thể thử lại hoặc chuyển sang COD.",
        "EXPIRED": "⏰ Giao dịch Ví MoMo đã hết hạn | chưa tạo đơn hàng và chưa thu tiền. Bạn có thể xác nhận lại nếu thẻ còn hiệu lực.",
        "CANCELLED": "🚫 Bạn đã huỷ thanh toán Ví MoMo | chưa tạo đơn hàng và chưa thu tiền. Bạn có thể chọn lại phương thức thanh toán.",
    }
    return {
        "dedup_key": f"momo_outcome:{op_id}:{st}",
        "text": text_by_status[st],
        "cards": [{
            "type": "payment_status_card",
            "taskId": task_id,
            "operationId": op_id,
            "paymentMethod": "MoMo",
            "paymentStatus": st,
            "orderStatus": "NOT_CREATED",
            "transactionId": outcome.get("transaction_id"),
            "isDemo": True,
            "message": outcome.get("message") or text_by_status[st],
        }],
        "actions": [],
    }


def build_worker_state_message(task_dict: dict[str, Any], state_view: dict[str, Any]) -> dict[str, Any] | None:
    """Converts an actionable TaskWorker state (ASKING_USER, AWAITING_CONFIRMATION, ORDERING, ORDERED) into a rich chat payload."""
    status = state_view.get("status")
    task_id = task_dict.get("taskId")

    if status == "ORDERED" and state_view.get("order"):
        order = state_view["order"]
        oid = order.get("order_id")
        code = order.get("order_code") or oid
        total = int(order.get("total") or 0)
        pm = order.get("payment_method") or "COD"
        ps = order.get("payment_status")
        tx = order.get("payment_transaction_id")
        if pm == "MoMo":
            if ps == "Paid":
                tx_note = f" | Mã GD: `{tx}`" if tx else ""
                order_text = f"✅ **Thanh toán MoMo thành công** & đã tạo đơn! Mã đơn **{code}** | tổng **{money(total)}**{tx_note}."
            else:
                order_text = f"⏳ Đã tạo đơn Ví MoMo! Mã đơn **{code}** | tổng **{money(total)}** (trạng thái thanh toán: {ps or 'chưa xác minh'})."
        else:
            order_text = (
                f"✅ Đã tạo đơn thành công! Mã đơn **{code}** — tổng **{money(total)}** · "
                "**Thanh toán khi nhận hàng** (chưa thu tiền)."
            )
        product_name = (
            state_view.get("candidate")
            or (task_dict.get("product") or {}).get("query")
            or "Sản phẩm"
        )
        return {
            "dedup_key": f"order:{oid or order.get('order_code')}",
            "text": order_text,
            "cards": [{
                "type": "order_card",
                "taskId": task_id,
                "orderId": oid,
                "orderCode": order.get("order_code"),
                "operationId": order.get("operation_id"),
                "total": order.get("total"),
                "status": order.get("status"),
                "paymentMethod": pm,
                "paymentStatus": ps,
                "paymentTransactionId": tx,
                "isDemoPayment": pm == "MoMo",
                "productName": product_name,
            }],
            "actions": (
                [{"label": "Huỷ đơn này", "style": "ghost", "actionType": "cancel_order", "payload": {"taskId": task_id, "orderId": oid}}]
                if oid and order.get("status") not in NON_CANCELLABLE_ORDER_STATUSES else []
            ) + [{"label": "🔍 Săn deal khác", "style": "primary", "actionType": "discover_lives", "payload": {}}],
        }

    if status == "ORDERING" and state_view.get("pending_order"):
        pend = state_view["pending_order"]
        pm = pend.get("payment_method") or "COD"
        pay = pend.get("payment") or {}
        op_id = pend.get("operation_id") or ""
        if pm == "MoMo" and pay.get("status") == "PAID":
            tx = pay.get("transaction_id") or ""
            return {
                "dedup_key": f"momo_paid_ordering:{op_id}",
                "text": (
                    f"✅ **Thanh toán MoMo thành công** (mã GD: `{tx}`), "
                    f"nhưng **tạo đơn hàng đang chờ xác nhận/đối soát** theo mã `{op_id}`. "
                    "Hệ thống sẽ tự đối soát và **không thanh toán lần hai**."
                ),
                "cards": [{
                    "type": "payment_status_card",
                    "taskId": task_id,
                    "operationId": op_id,
                    "paymentMethod": "MoMo",
                    "paymentStatus": "PAID",
                    "orderStatus": "PENDING",
                    "transactionId": tx,
                    "isDemo": True,
                }],
                "actions": [],
            }
        if pm == "MoMo" and pay.get("status") == "PENDING":
            return {
                "dedup_key": f"momo_pending:{op_id}",
                "text": "⏳ Đang chờ xác nhận thanh toán **Ví MoMo**. Đơn hàng sẽ được tạo sau khi thanh toán thành công.",
                "cards": [{
                    "type": "payment_status_card",
                    "taskId": task_id,
                    "operationId": op_id,
                    "paymentMethod": "MoMo",
                    "paymentStatus": "PENDING",
                    "orderStatus": "WAITING_PAYMENT",
                    "transactionId": pay.get("transaction_id"),
                    "expiresAt": pay.get("expires_at"),
                    "isDemo": True,
                }],
                "actions": [],
            }
        return None

    if status == "AWAITING_CONFIRMATION" and state_view.get("card"):
        card = state_view["card"]
        voucher = f" (đã áp mã {card['voucher_applied']})" if card.get("voucher_applied") else ""
        ev_lines = [evidence_line(e) for e in (card.get("evidence") or [])]
        return {
            "dedup_key": f"card:{card['card_id']}",
            "text": f"🎉 Đã tìm thấy deal khớp mọi điều kiện: **{card.get('name', 'Sản phẩm')}** — tổng **{money(card['total'])}**{voucher}. Bạn chọn phương thức thanh toán và xác nhận đặt đơn nhé?",
            "cards": [{
                "type": "confirm_card",
                "taskId": task_id,
                "cardId": card["card_id"],
                "liveId": task_dict.get("liveId"),
                "liveProductId": card.get("live_product_id"),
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
        return self._preferences_from_row(account_id, row)

    @staticmethod
    def _preferences_from_row(account_id: str, row: BuyerPreference | None) -> BuyerPreferences:
        if row is None:
            return BuyerPreferences(account_id=account_id)
        favs = [FavoriteCreator.model_validate(f) for f in (row.favorite_creators or [])]
        pdata = dict(getattr(row, "profile_data", None) or {})
        raw_pm = str(pdata.get("preferred_payment_method") or "COD")
        pm: Literal["COD", "MoMo"] = "MoMo" if raw_pm == "MoMo" else "COD"
        raw_specs = pdata.get("preferred_specs") if isinstance(pdata.get("preferred_specs"), dict) else {}
        clean_specs = {
            k: v for k, v in raw_specs.items()
            if k in KNOWN_SPEC_KEYS and v not in (None, "")
        }
        return BuyerPreferences(
            account_id=account_id,
            favorite_creators=favs,
            preferred_categories=list(row.preferred_categories or []),
            default_max_total_vnd=row.default_max_total_vnd,
            default_close_mode="auto_order" if row.default_close_mode == "auto_order" else "confirm_first",
            preferred_payment_method=pm,
            preferred_specs=clean_specs,
            style_notes=[str(n) for n in (pdata.get("style_notes") or []) if str(n).strip()][:5],
            recent_purchases=list(pdata.get("recent_purchases") or [])[:10],
            learned_stats=dict(pdata.get("learned_stats") or {}),
        )

    @staticmethod
    async def _lock_profile(session, account_id: str) -> BuyerPreference:
        # Serialize read/modify/write across chat edits, favorites and passive learning.
        await session.execute(insert(BuyerPreference).values(account_id=account_id).on_conflict_do_nothing())
        rows = await session.scalars(select(BuyerPreference).where(
            BuyerPreference.account_id == account_id
        ).with_for_update())
        return rows.one()

    async def update_preferences(
        self,
        account_id: str,
        patch: dict[str, Any],
        *,
        merge: bool = True,
    ) -> BuyerPreferences:
        """Updates durable buyer profile preferences cleanly (supports both chat merge and form replace)."""
        async with self.db.session.begin() as s:
            row = await self._lock_profile(s, account_id)
            pdata = dict(getattr(row, "profile_data", None) or {})

            if "preferred_categories" in patch:
                incoming = [str(c).strip() for c in (patch.get("preferred_categories") or []) if str(c).strip()]
                if merge:
                    merged: list[str] = list(row.preferred_categories or [])
                    seen = {c.lower() for c in merged}
                    for c in incoming:
                        if c.lower() not in seen:
                            merged.append(c)
                            seen.add(c.lower())
                    row.preferred_categories = merged[:8]
                else:
                    dedup: list[str] = []
                    seen = set()
                    for c in incoming:
                        if c.lower() not in seen:
                            dedup.append(c)
                            seen.add(c.lower())
                    row.preferred_categories = dedup[:8]

            if "default_max_total_vnd" in patch:
                val = patch.get("default_max_total_vnd")
                if val is None or val == "" or val == 0:
                    if not merge:
                        row.default_max_total_vnd = None
                else:
                    try:
                        iv = int(val)
                        if iv > 0:
                            row.default_max_total_vnd = iv
                    except (TypeError, ValueError):
                        pass

            if "default_close_mode" in patch and patch.get("default_close_mode") in ("auto_order", "confirm_first"):
                row.default_close_mode = str(patch["default_close_mode"])

            if "preferred_payment_method" in patch and patch.get("preferred_payment_method") in ("COD", "MoMo"):
                pdata["preferred_payment_method"] = str(patch["preferred_payment_method"])
                pdata["explicit_payment_method"] = True

            if "preferred_specs" in patch and isinstance(patch.get("preferred_specs"), dict):
                cur_specs = dict(pdata.get("preferred_specs") or {}) if merge else {}
                for k, v in patch["preferred_specs"].items():
                    if k not in KNOWN_SPEC_KEYS:
                        continue
                    if v is None or str(v).strip() == "":
                        cur_specs.pop(k, None)
                    else:
                        cur_specs[k] = v.strip() if isinstance(v, str) else v
                pdata["preferred_specs"] = cur_specs

            if "style_notes" in patch:
                incoming_notes = [str(n).strip() for n in (patch.get("style_notes") or []) if str(n).strip()]
                if merge:
                    cur_notes = [str(n) for n in (pdata.get("style_notes") or []) if str(n).strip()]
                    pdata["style_notes"] = list(dict.fromkeys([*cur_notes, *incoming_notes]))[:5]
                else:
                    pdata["style_notes"] = list(dict.fromkeys(incoming_notes))[:5]

            row.profile_data = pdata
            row.updated_at = datetime.now(UTC)

        return await self.get_preferences(account_id)

    async def reset_profile(self, account_id: str) -> BuyerPreferences:
        """Clears saved shopping preferences and learned history while keeping favorite KOL/KOCs intact."""
        async with self.db.session.begin() as s:
            row = (await s.scalars(select(BuyerPreference).where(
                BuyerPreference.account_id == account_id
            ).with_for_update())).one_or_none()
            if row is not None:
                row.preferred_categories = []
                row.default_max_total_vnd = None
                row.default_close_mode = "confirm_first"
                row.profile_data = {}
                row.updated_at = datetime.now(UTC)
        return await self.get_preferences(account_id)

    async def learn_from_hunt(
        self,
        account_id: str,
        *,
        category: str | None = None,
        query: str | None = None,
        budget_vnd: int | None = None,
    ) -> None:
        """Passively updates buyer profile stats from started hunts without overriding explicit user choices."""
        inferred = _extract_preference_patch(f"{category or ''} {query or ''}").get("preferred_categories") or []
        cat_candidates = [*inferred]
        if category and len(category.strip()) <= 40 and not cat_candidates:
            cat_candidates.append(category.strip())
        async with self.db.session.begin() as s:
            row = await self._lock_profile(s, account_id)
            if cat_candidates:
                cur_cats = list(row.preferred_categories or [])
                seen = {c.lower() for c in cur_cats}
                for c in cat_candidates:
                    if c.lower() not in seen and len(cur_cats) < 6:
                        cur_cats.append(c)
                        seen.add(c.lower())
                row.preferred_categories = cur_cats
            pdata = dict(getattr(row, "profile_data", None) or {})
            stats = dict(pdata.get("learned_stats") or {})
            stats["huntsCount"] = int(stats.get("huntsCount") or 0) + 1
            if isinstance(budget_vnd, int) and budget_vnd > 0:
                stats["lastBudgetVnd"] = budget_vnd
            stats["updatedAt"] = datetime.now(UTC).isoformat()
            pdata["learned_stats"] = stats
            row.profile_data = pdata
            row.updated_at = datetime.now(UTC)

    async def learn_from_order(
        self,
        account_id: str,
        *,
        order_id: str,
        product_id: str | None = None,
        name: str | None = None,
        category: str | None = None,
        total_vnd: int = 0,
        payment_method: str = "COD",
        shop_name: str | None = None,
    ) -> BuyerPreferences:
        """Passively learns from confirmed orders (idempotent by order_id)."""
        async with self.db.session.begin() as s:
            row = await self._lock_profile(s, account_id)
            recorded = await s.execute(
                insert(LearnedOrder).values(account_id=account_id, order_id=order_id)
                .on_conflict_do_nothing().returning(LearnedOrder.order_id)
            )
            if recorded.scalar_one_or_none() is None:
                return self._preferences_from_row(account_id, row)
            pdata = dict(getattr(row, "profile_data", None) or {})
            purchases = list(pdata.get("recent_purchases") or [])

            purchases.insert(0, {
                "orderId": order_id,
                "productId": product_id,
                "name": name or "Sản phẩm livestream",
                "category": category,
                "price": int(total_vnd or 0),
                "paymentMethod": payment_method,
                "shopName": shop_name,
                "orderedAt": datetime.now(UTC).isoformat(),
            })
            pdata["recent_purchases"] = purchases[:10]

            stats = dict(pdata.get("learned_stats") or {})
            prev_n = int(stats.get("totalOrders") or 0)
            prev_avg = int(stats.get("avgOrderVnd") or 0)
            new_n = prev_n + 1
            new_avg = int(round((prev_avg * prev_n + int(total_vnd or 0)) / new_n)) if total_vnd > 0 else prev_avg
            stats["totalOrders"] = new_n
            if new_avg > 0:
                stats["avgOrderVnd"] = new_avg
            stats["lastPaymentMethod"] = payment_method
            stats["updatedAt"] = datetime.now(UTC).isoformat()
            pdata["learned_stats"] = stats

            if not pdata.get("explicit_payment_method") and payment_method in ("COD", "MoMo"):
                pdata["preferred_payment_method"] = payment_method

            inferred = _extract_preference_patch(f"{category or ''} {name or ''}").get("preferred_categories") or []
            if inferred:
                cur_cats = list(row.preferred_categories or [])
                seen = {c.lower() for c in cur_cats}
                for c in inferred:
                    if c.lower() not in seen and len(cur_cats) < 6:
                        cur_cats.append(c)
                        seen.add(c.lower())
                row.preferred_categories = cur_cats

            row.profile_data = pdata
            row.updated_at = datetime.now(UTC)

        return await self.get_preferences(account_id)

    async def toggle_favorite_creator(self, account_id: str, creator: FavoriteCreator) -> tuple[bool, BuyerPreferences]:
        """Adds or removes creator from favorite list. Returns (is_now_favorite, updated_preferences)."""
        async with self.db.session.begin() as s:
            row = await self._lock_profile(s, account_id)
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
            row = (await s.scalars(select(BuyerPreference).where(
                BuyerPreference.account_id == account_id
            ).with_for_update())).one_or_none()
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

        if not created:
            await self._refresh_order_cards_on_load(session_row.session_id, grant.account_id, client)
        msgs = await self.list_messages(session_row.session_id)
        async with self.db.session() as s:
            fresh = await s.get(ChatSession, session_row.session_id)
        return fresh or session_row, msgs

    async def _sync_order_card_in_session(
        self,
        session_id: str,
        order_id: str,
        new_status: str,
        *,
        remove_cancel_action: bool = True,
    ) -> None:
        """Updates persisted order_card status and removes cancel_order button so reloads stay accurate."""
        async with self.db.session.begin() as s:
            rows = (
                await s.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == session_id)
                    .order_by(ChatMessage.id.desc())
                    .limit(80)
                )
            ).all()
            for msg in rows:
                cards = list(msg.cards or [])
                actions = list(msg.actions or [])
                cards_changed = False
                new_cards: list[dict[str, Any]] = []
                for card in cards:
                    if isinstance(card, dict) and card.get("type") == "order_card" and card.get("orderId") == order_id:
                        if card.get("status") != new_status:
                            cards_changed = True
                        new_cards.append({**card, "status": new_status})
                    else:
                        new_cards.append(card)
                new_actions = actions
                actions_changed = False
                if remove_cancel_action and actions:
                    filtered = [
                        a for a in actions
                        if not (
                            isinstance(a, dict)
                            and a.get("actionType") == "cancel_order"
                            and (a.get("payload") or {}).get("orderId") == order_id
                        )
                    ]
                    if len(filtered) != len(actions):
                        new_actions = filtered
                        actions_changed = True
                if cards_changed:
                    msg.cards = new_cards
                if actions_changed:
                    msg.actions = new_actions

    async def _refresh_order_cards_on_load(self, session_id: str, account_id: str, client: Any) -> None:
        """Reconciles still-cancellable order_cards with DB task status & platform order status on session load."""
        msgs = await self.list_messages(session_id)
        pending_checks: list[tuple[str, str | None]] = []
        seen_oids: set[str] = set()
        for m in msgs:
            has_cancel_btn = any(
                isinstance(a, dict) and a.get("actionType") == "cancel_order"
                for a in (m.get("actions") or [])
            )
            if not has_cancel_btn:
                continue
            for card in m.get("cards") or []:
                if isinstance(card, dict) and card.get("type") == "order_card":
                    oid = card.get("orderId")
                    if oid and oid not in seen_oids:
                        seen_oids.add(oid)
                        pending_checks.append((oid, card.get("taskId") or m.get("taskId")))

        if not pending_checks:
            return

        get_order_fn = getattr(client, "get_order", None)
        for oid, tid in pending_checks:
            if tid:
                async with self.db.session() as s:
                    row = (
                        await s.execute(
                            select(Task, Grant.account_id)
                            .join(Grant, Grant.id == Task.grant_id)
                            .where(Task.task_id == tid)
                        )
                    ).first()
                if row is not None and row[1] == account_id and row[0].status == "CANCELLED":
                    await self._sync_order_card_in_session(session_id, oid, "Cancelled", remove_cancel_action=True)
                    continue
            if callable(get_order_fn):
                try:
                    live_order = await get_order_fn(oid)
                except PlatformError as err:
                    if err.status == 404 or err.code == "NOT_FOUND":
                        await self._sync_order_card_in_session(session_id, oid, "NotFound", remove_cancel_action=True)
                    continue
                except Exception:
                    continue
                if live_order.status in NON_CANCELLABLE_ORDER_STATUSES:
                    if live_order.status == "Cancelled" and tid:
                        async with self.db.session.begin() as s:
                            tr = await s.get(Task, tid)
                            if tr is not None:
                                tr.status = "CANCELLED"
                    await self._sync_order_card_in_session(session_id, oid, live_order.status, remove_cancel_action=True)

    async def _seed_greeting(self, session_row: ChatSession, grant: Grant, client: Any) -> None:
        prefs = await self.get_preferences(grant.account_id)
        ctx = session_row.context or {}
        live_id = ctx.get("liveId")
        if live_id:
            try:
                live = await client.get_live(live_id)
                if live.status == "live":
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

        profile_bits: list[str] = []
        if prefs.favorite_creators:
            profile_bits.append(f"{len(prefs.favorite_creators)} KOC yêu thích")
        if prefs.preferred_categories:
            profile_bits.append(f"gu {', '.join(prefs.preferred_categories[:3])}")
        if prefs.default_max_total_vnd:
            profile_bits.append(f"tầm giá ≤ {money(prefs.default_max_total_vnd)}")
        if prefs.preferred_specs:
            profile_bits.append(", ".join(_spec_pref_label(k, v) for k, v in list(prefs.preferred_specs.items())[:2]))
        profile_note = (
            f" Mình đã ghi nhớ hồ sơ của bạn ({', '.join(profile_bits)})."
            if profile_bits else ""
        )
        text = (
            f"Xin chào! Mình là **Mo:Live**, trợ lý săn deal livestream.{profile_note} "
            "Bạn muốn mình gợi ý sản phẩm hợp gu, xem lịch live, hay săn đích danh một món nào?"
        )
        suggest_budget = prefs.default_max_total_vnd
        suggest_label = "Gợi ý " + (", ".join(prefs.preferred_categories[:2]) or "sản phẩm")
        if suggest_budget:
            suggest_label += f" ≤ {money(suggest_budget)}"
        actions = [
            {"label": "Live đang phát", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live"}},
            {"label": suggest_label, "style": "ghost", "actionType": "discover_products", "payload": {"maxTotalVnd": suggest_budget} if suggest_budget else {}},
            {"label": "Hồ sơ mua sắm", "style": "ghost", "actionType": "view_preferences", "payload": {}},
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
        order_update: dict[str, Any] | None = None
        if text and text.strip():
            emitted.append(await self.append_message(session_id, "user", text.strip()))

        if action and action.get("type"):
            reply = await self._handle_action(session_row, grant, client, action["type"], action.get("payload") or {})
            if isinstance(reply, dict) and "_order_update" in reply:
                order_update = reply.pop("_order_update")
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
        latest_prefs = await self.get_preferences(grant.account_id)
        result: dict[str, Any] = {
            "sessionId": session_id,
            "messages": emitted,
            "draft": (latest_session.draft if latest_session else {}) or {},
            "activeTask": active_task,
            "preferences": latest_prefs.model_dump(mode="json", by_alias=True),
        }
        if order_update is not None:
            result["orderUpdate"] = order_update
        return result

    async def _active_task_summary(self, task_id: str | None) -> dict[str, Any] | None:
        if not task_id:
            return None
        state = await self.runtime.get_state(task_id)
        if state is None:
            return None
        return {"taskId": task_id, **state}

    async def resolve_active_task_id(self, account_id: str, preferred_task_id: str | None = None) -> str | None:
        """Finds a live running task for this account across chat sessions and /console."""

        async with self.db.session() as s:
            rows = (
                await s.execute(
                    select(Task, Grant.account_id)
                    .join(Grant, Grant.id == Task.grant_id)
                    .where(Task.status.not_in(NOT_RUNNING))
                )
            ).all()
        for task_row, acc_id in sorted(rows, key=lambda row: row[0].task_id != preferred_task_id):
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
                    {"label": "🔴 Xem live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}},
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
                status=payload.get("status") or "live",
                shop_id=payload.get("shopId"),
                host_id=payload.get("hostId"),
                q=payload.get("q"),
                favorite_only=bool(payload.get("favoriteOnly")),
            )

        if action_type == "discover_creators":
            return await self._do_discover_creators(sid, client, prefs, q=payload.get("q"))

        if action_type == "discover_products":
            selected_limit = payload.get("maxTotalVnd")
            if type(selected_limit) is int and selected_limit > 0:
                _clean_draft_prices(draft)
                draft.update(maxTotalVnd=selected_limit, priceLimitsNormalized=True)
                await self._save_draft(sid, draft)
            return await self._do_discover_products(
                sid, client, prefs,
                query=payload.get("query"),
                max_total_vnd=draft.get("maxTotalVnd"),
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
                "closeMode": draft.get("closeMode") or "confirm_first",
            })
            if not draft.get("maxTotalVnd") and not draft.get("maxUnitPriceVnd") and price > 0:
                suggested = price + 20_000
                grant_cap = grant.limits.get("maxOrderTotalVnd")
                if grant_cap:
                    suggested = min(suggested, int(grant_cap))
                draft["maxTotalVnd"] = suggested
            await self._save_draft(sid, draft)
            return await self._reply_draft_summary(
                sid, draft, grant,
                prefix=f"Đã chọn đích danh **{name}** ({money(price)}).",
                prefs=prefs,
            )

        if action_type == "view_preferences":
            return await self._do_view_preferences(sid, prefs)

        if action_type == "apply_profile_defaults":
            applied_parts: list[str] = []
            suggestion = _build_profile_suggestion_action(prefs, draft, grant)
            eligible = suggestion["payload"] if suggestion else {}
            max_total = eligible.get("maxTotalVnd")
            if max_total is not None and max_total == payload.get("maxTotalVnd"):
                draft["maxTotalVnd"] = max_total
                applied_parts.append(f"ngân sách ≤ {money(max_total)}")
            offered_specs = payload.get("specs")
            if isinstance(offered_specs, list):
                for spec in eligible.get("specs", []):
                    if spec in offered_specs:
                        draft["specs"] = [*(draft.get("specs") or []), spec]
                        applied_parts.append(_spec_pref_label(spec["key"], spec["value"]))
            if eligible.get("closeMode") and eligible["closeMode"] == payload.get("closeMode"):
                draft["closeMode"] = eligible["closeMode"]
                applied_parts.append("tự động đặt COD")
            if not applied_parts:
                return await self._reply_draft_summary(
                    sid, draft, grant, prefix="Gợi ý cũ không còn phù hợp. Đây là bản nháp hiện tại:", prefs=prefs,
                )
            await self._save_draft(sid, draft)
            label_summary = ", ".join(applied_parts)
            return await self._reply_draft_summary(
                sid, draft, grant,
                prefix=f"Đã áp dụng theo lựa chọn của bạn ({label_summary}):",
                prefs=prefs,
            )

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
            _clean_draft_prices(draft)
            draft["maxTotalVnd"] = amount
            await self._save_draft(sid, draft)
            return await self._reply_draft_summary(sid, draft, grant, prefix=f"Đã cập nhật giá tối đa **{money(amount)}** (gồm phí ship).")

        if action_type == "set_close_mode":
            mode = "auto_order" if payload.get("closeMode") == "auto_order" else "confirm_first"
            draft["closeMode"] = mode
            await self._save_draft(sid, draft)
            label = "Tự động đặt COD khi đạt" if mode == "auto_order" else "Hỏi bạn xác nhận trước khi đặt"
            return await self._reply_draft_summary(sid, draft, grant, prefix=f"Đã đổi cách chốt sang: **{label}**.")

        if action_type == "review_hunt":
            return await self._reply_draft_summary(sid, draft, grant, prefix="Xem lại quyền cho nhiệm vụ này.")

        if action_type == "start_hunt":
            if payload.get("draftSignature") and payload["draftSignature"] != _draft_signature(draft):
                return await self._reply_draft_summary(sid, draft, grant, prefix="Xác nhận lại bản nháp hiện tại.")
            if (draft.get("closeMode") == "auto_order" and (payload.get("permissions") or {}).get("placeOrder") is True
                    and payload.get("draftSignature") != _draft_signature(draft)):
                return await self._reply_draft_summary(sid, draft, grant, prefix="Xác nhận lại ủy quyền cho bản nháp hiện tại.")
            return await self._start_hunt_from_draft(
                session_row,
                draft,
                grant,
                client,
                acknowledge_custom_notes=payload.get("acknowledgeCustomNotes") is True,
                consent=payload.get("permissions") or {}, payment_method=payload.get("paymentMethod"),
            )

        if action_type == "reset_draft":
            await self._save_draft(sid, {})
            return await self.append_message(
                sid, "assistant", "Đã xoá bản nháp hiện tại. Bạn muốn tìm sản phẩm hay xem lịch live nào?",
                actions=[{"label": "🔴 Live đang phát & Lịch live", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}}],
            )

        # ---- Actions on a running hunting task (or completed order) ----
        task_id = payload.get("taskId") or await self.resolve_active_task_id(grant.account_id, session_row.active_task_id)
        if task_id:
            async with self.db.session() as session:
                # A buyer can always stop their original worker after reconnecting.
                owned_task = await account_task(session, task_id, grant.account_id)
            if owned_task is None or (action_type != "stop_task" and owned_task.grant_id != grant.id):
                raise ApiError(404, "TASK_NOT_FOUND")
        if action_type == "stop_task":
            stopped, _, msg = await self.stop_running_task(grant.account_id, task_id=task_id, session_id=sid)
            if stopped and msg is not None:
                return msg
            return await self.append_message(sid, "assistant", "Hiện không có task săn deal nào đang chạy.")

        if action_type == "cancel_order":
            return await self._handle_cancel_order(sid, grant, client, draft, task_id=task_id, order_id=payload.get("orderId"))

        if not task_id:
            return await self.append_message(sid, "assistant", "Hiện chưa có task săn deal nào đang chạy.")

        if action_type == "confirm_card":
            payment_method = str(payload.get("paymentMethod") or payload.get("payment_method") or "COD")
            supported_fn = getattr(self.runtime, "supported_payment_methods", None)
            supported = supported_fn(grant.limits) if callable(supported_fn) else ["COD"]
            if payment_method not in supported:
                return await self.append_message(
                    sid,
                    "assistant",
                    f"Kết nối/hệ thống hiện chỉ hỗ trợ {', '.join(supported)}, không thể dùng phương thức {payment_method}.",
                    task_id=task_id,
                )

            await self.runtime.submit_user_action(
                task_id,
                {
                    "type": "USER_CONFIRMED",
                    "card_id": payload.get("cardId"),
                    "payment_method": payment_method,
                },
            )
            post_state = await self.runtime.get_state(task_id)
            async with self.db.session() as s:
                task_row = await s.get(Task, task_id)
            task_dict = task_row.task if task_row is not None else {"taskId": task_id}

            if post_state:
                if post_state.get("status") in FINISHED and task_row is not None and task_row.status != post_state.get("status"):
                    async with self.db.session.begin() as s:
                        tr = await s.get(Task, task_id)
                        if tr is not None:
                            tr.status = str(post_state["status"])
                        cs = await s.get(ChatSession, sid)
                        if cs is not None and cs.active_task_id == task_id:
                            cs.active_task_id = None

                if post_state.get("status") == "ORDERED" and post_state.get("order"):
                    od = post_state["order"]
                    try:
                        await self.learn_from_order(
                            grant.account_id,
                            order_id=str(od.get("order_id") or od.get("orderId") or task_id),
                            product_id=str(od.get("product_id") or (task_dict.get("product") or {}).get("targetProductId") or "") or None,
                            name=str(od.get("product_name") or (task_dict.get("product") or {}).get("query") or "") or None,
                            category=(task_dict.get("product") or {}).get("category"),
                            total_vnd=int(od.get("total") or 0),
                            payment_method=str(od.get("payment_method") or payment_method),
                            shop_name=od.get("shop_name"),
                        )
                    except Exception:
                        log.debug("learn_from_order failed for task %s", task_id, exc_info=True)
                    rich = build_worker_state_message(task_dict, post_state)
                    if rich is not None:
                        return await self.append_message(
                            sid,
                            "assistant",
                            rich["text"],
                            cards=rich["cards"],
                            actions=rich["actions"],
                            task_id=task_id,
                        )
                if post_state.get("status") == "ORDERING" and post_state.get("pending_order"):
                    rich = build_worker_state_message(task_dict, post_state)
                    if rich is not None:
                        return await self.append_message(
                            sid,
                            "assistant",
                            rich["text"],
                            cards=rich["cards"],
                            actions=rich["actions"],
                            task_id=task_id,
                        )
                    return await self.append_message(
                        sid,
                        "assistant",
                        "⏳ Đã gửi xác nhận, đang xử lý đơn (Thanh toán khi nhận hàng)...",
                        task_id=task_id,
                    )
                if post_state.get("last_payment_outcome"):
                    pm_msg = build_payment_outcome_message(task_dict, post_state["last_payment_outcome"])
                    if pm_msg is not None:
                        return await self.append_message(
                            sid,
                            "assistant",
                            pm_msg["text"],
                            cards=pm_msg["cards"],
                            actions=pm_msg["actions"],
                            task_id=task_id,
                        )
                reasons = [r for r in (post_state.get("reasons") or []) if r]
                if reasons:
                    explained = next((note(r) for r in reversed(reasons) if note(r)), reasons[-1])
                    return await self.append_message(
                        sid,
                        "assistant",
                        f"⚠️ Chưa thể đặt đơn: {explained}.",
                        task_id=task_id,
                    )

            return await self.append_message(
                sid,
                "assistant",
                "⏳ Đã gửi xác nhận, đang xử lý đơn...",
                task_id=task_id,
            )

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
                "public_reply": str(payload.get("publicReply") or "").strip()[:150],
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

        return await self.append_message(sid, "assistant", "Mình chưa hỗ trợ thao tác này. Bạn nhắn trực tiếp nhu cầu cho mình nhé!")

    async def _handle_cancel_order(
        self,
        sid: str,
        grant: Grant,
        client: Any,
        draft: dict[str, Any],
        *,
        task_id: str | None,
        order_id: str | None,
    ) -> dict[str, Any]:
        """Verifies order existence & live status before cancelling, preventing duplicate cancels and syncing UI cards."""
        if not order_id:
            return await self.append_message(sid, "assistant", "Không tìm thấy mã đơn cần hủy.")
        if "order" not in grant.scopes:
            return await self.append_message(sid, "assistant", "Kết nối hiện tại không có quyền hủy đơn.")

        owned_task_id: str | None = None
        if task_id:
            async with self.db.session() as s:
                row = (
                    await s.execute(
                        select(Task, Grant.account_id)
                        .join(Grant, Grant.id == Task.grant_id)
                        .where(Task.task_id == task_id)
                    )
                ).first()
            if row is not None and row[1] == grant.account_id:
                owned_task_id = row[0].task_id
                if row[0].status == "CANCELLED":
                    await self._sync_order_card_in_session(sid, order_id, "Cancelled", remove_cancel_action=True)
                    msg = await self.append_message(
                        sid,
                        "assistant",
                        "Đơn hàng này đã được hủy trước đó, không cần hủy lại.",
                        task_id=owned_task_id,
                    )
                    msg["_order_update"] = {"orderId": order_id, "status": "Cancelled", "cancellable": False}
                    return msg

        # Verify order existence and current status on platform BEFORE attempting cancellation.
        get_order_fn = getattr(client, "get_order", None)
        if callable(get_order_fn):
            try:
                existing = await get_order_fn(order_id)
            except PlatformError as err:
                if err.status == 404 or err.code == "NOT_FOUND":
                    await self._sync_order_card_in_session(sid, order_id, "NotFound", remove_cancel_action=True)
                    msg = await self.append_message(
                        sid,
                        "assistant",
                        "Đơn hàng này không còn tồn tại trên hệ thống.",
                        task_id=owned_task_id,
                    )
                    msg["_order_update"] = {"orderId": order_id, "status": "NotFound", "cancellable": False}
                    return msg
                if err.status in (401, 403):
                    return await self.append_message(
                        sid,
                        "assistant",
                        "Phiên kết nối không còn quyền kiểm tra hoặc hủy đơn này, bạn hãy kết nối lại nhé.",
                        task_id=owned_task_id,
                    )
                return await self.append_message(
                    sid,
                    "assistant",
                    "Chưa kiểm tra được trạng thái đơn từ nền tảng do lỗi tạm thời, bạn thử lại sau giây lát.",
                    task_id=owned_task_id,
                )

            if existing.status == "Cancelled":
                if owned_task_id:
                    async with self.db.session.begin() as s:
                        tr = await s.get(Task, owned_task_id)
                        if tr is not None:
                            tr.status = "CANCELLED"
                await self._sync_order_card_in_session(sid, order_id, "Cancelled", remove_cancel_action=True)
                msg = await self.append_message(
                    sid,
                    "assistant",
                    "Đơn hàng này đã được hủy trước đó trên hệ thống, không thể hủy lại.",
                    task_id=owned_task_id,
                )
                msg["_order_update"] = {"orderId": order_id, "status": "Cancelled", "cancellable": False}
                return msg

            if existing.status in NON_CANCELLABLE_ORDER_STATUSES:
                await self._sync_order_card_in_session(sid, order_id, existing.status, remove_cancel_action=True)
                msg = await self.append_message(
                    sid,
                    "assistant",
                    f"Không thể hủy đơn vì đơn đang ở trạng thái {existing.status}.",
                    task_id=owned_task_id,
                )
                msg["_order_update"] = {"orderId": order_id, "status": existing.status, "cancellable": False}
                return msg

        try:
            await client.cancel_order(order_id, f"cancel:{order_id}", reason="Người dùng hủy qua Mo:Live")
        except PlatformError as err:
            if err.status == 404 or err.code == "NOT_FOUND":
                await self._sync_order_card_in_session(sid, order_id, "NotFound", remove_cancel_action=True)
                msg = await self.append_message(
                    sid,
                    "assistant",
                    "Đơn hàng này không còn tồn tại trên hệ thống.",
                    task_id=owned_task_id,
                )
                msg["_order_update"] = {"orderId": order_id, "status": "NotFound", "cancellable": False}
                return msg
            if err.code == "ORDER_NOT_CANCELLABLE":
                await self._sync_order_card_in_session(sid, order_id, "Shipped", remove_cancel_action=True)
                msg = await self.append_message(
                    sid,
                    "assistant",
                    "Đơn đã được xử lý hoặc bàn giao vận chuyển nên không thể hủy.",
                    task_id=owned_task_id,
                )
                msg["_order_update"] = {"orderId": order_id, "status": "Shipped", "cancellable": False}
                return msg
            if err.status in (401, 403):
                return await self.append_message(
                    sid,
                    "assistant",
                    "Phiên kết nối không còn quyền hủy đơn này, vui lòng kết nối lại.",
                    task_id=owned_task_id,
                )
            return await self.append_message(
                sid,
                "assistant",
                "Chưa hủy được đơn lúc này do lỗi tạm thời từ nền tảng, bạn vui lòng thử lại.",
                task_id=owned_task_id,
            )

        if owned_task_id:
            async with self.db.session.begin() as s:
                row = await s.get(Task, owned_task_id)
                if row is not None:
                    row.status = "CANCELLED"
        await self._sync_order_card_in_session(sid, order_id, "Cancelled", remove_cancel_action=True)
        await self._save_draft(sid, draft, active_task_id=None)
        msg = await self.append_message(
            sid,
            "assistant",
            "Đã hủy đơn hàng và hoàn kho thành công.",
            task_id=owned_task_id,
        )
        msg["_order_update"] = {"orderId": order_id, "status": "Cancelled", "cancellable": False}
        return msg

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

        available_categories = await self._load_dynamic_categories(client, (session_row.context or {}).get("liveId") or draft.get("liveId"))
        raw_intent = await self._classify_intent(
            text,
            session_row,
            active_state,
            prefs,
            available_categories=available_categories,
        )
        ok, err_msg, intent = validate_chat_action(
            raw_intent, text=text,
            active_state=active_state,
            active_task_id=active_tid,
            grant=grant,
        )
        if not ok:
            return await self.append_message(sid, "assistant", err_msg or "Chưa thể thực hiện thao tác này lúc này.")

        if intent.intent == "stop_task":
            return await self._handle_action(session_row, grant, client, "stop_task", {"taskId": active_tid})

        if intent.intent == "confirm_card":
            card = active_state["card"]
            return await self.append_message(sid, "assistant", f"Xác nhận đúng thẻ {card['card_id']} với tổng {money(card['total'])}?",
                actions=[{"label": "Xác nhận đặt COD", "actionType": "confirm_card", "style": "primary",
                          "payload": {"taskId": active_tid, "cardId": card["card_id"], "paymentMethod": "COD"}}])

        if intent.intent == "reject_card":
            return await self._handle_action(
                session_row, grant, client, "reject_card",
                {"taskId": active_tid, "cardId": active_state["card"]["card_id"]},
            )

        if intent.intent in ("accept_approx", "reask_approx"):
            uq = active_state["question_for_user"]
            return await self._handle_action(
                session_row, grant, client, "answer_prompt",
                {"taskId": active_tid, "questionId": uq["question_id"], "choice": "accept" if intent.intent == "accept_approx" else "reask"},
            )

        uq = (active_state or {}).get("question_for_user") or {}
        if (uq.get("reason_code") == "SELLER_NEEDS_CONTEXT" and 0 < len(text.strip()) <= 150
                and intent.intent in ("configure_or_hunt", "help")):
            fragments = [f.quote for f in grounded_candidates(text, intent.buyer_facts) if f.shopping_context]
            reply = fragments[0] if fragments and "live.comment" in grant.scopes else ""
            return await self._handle_action(
                session_row, grant, client, "answer_prompt",
                {"taskId": active_tid, "questionId": uq["question_id"], "publicReply": reply},
            )
        if intent.intent == "update_running_task":
            return await self._handle_action(
                session_row, grant, client, "update_budget",
                {"taskId": active_tid, "maxTotalVnd": intent.budget_vnd},
            )

        if intent.intent == "start_hunt":
            return await self._reply_draft_summary(sid, draft, grant, prefix="Xem lại quyền cho nhiệm vụ này.")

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

        if intent.intent == "view_preferences":
            return await self._do_view_preferences(sid, prefs)

        if intent.intent == "update_preferences":
            return await self._do_update_preferences(sid, grant.account_id, text, intent)

        if intent.intent in ("discover_products", "configure_or_hunt"):
            return await self._do_parse_and_recommend(
                session_row,
                grant,
                client,
                prefs,
                draft,
                text,
                intent,
                available_categories=available_categories,
            )

        if active_state:
            st_name = active_state.get("status")
            if st_name == "AWAITING_CONFIRMATION":
                return await self.append_message(
                    sid,
                    "assistant",
                    "Thẻ chốt đơn đang chờ quyết định của bạn. Để đảm bảo an toàn, vui lòng bấm trực tiếp nút xác nhận thanh toán hoặc từ chối trên thẻ deal phía trên nhé.",
                    task_id=active_tid,
                )
            if st_name == "ASKING_USER":
                return await self.append_message(
                    sid,
                    "assistant",
                    "Mình đang chờ bạn chọn phương án trên thẻ câu hỏi phía trên. Vui lòng bấm trực tiếp nút trên thẻ để mình tiếp tục xử lý nhé.",
                    task_id=active_tid,
                )

        return await self.append_message(
            sid, "assistant",
            "Mình có thể giúp bạn: tìm sản phẩm đang bán trong live, xem lịch live sắp phát, lưu KOL/KOC yêu thích, hoặc săn deal đích danh và chốt đơn giúp bạn. Bạn muốn thử gì trước?",
            actions=[
                {"label": "🔴 Xem live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}},
                {"label": "⭐ KOL/KOC yêu thích", "style": "ghost", "actionType": "discover_creators", "payload": {}},
            ],
        )

    async def _load_dynamic_categories(self, client: Any, live_id: str | None = None) -> list[Any]:
        """Fetches real product categories from platform DB via GET /categories (TTL-cached), falling back to live cart."""
        cats: list[Any] = []
        list_cats = getattr(client, "list_categories", None)
        if callable(list_cats):
            try:
                cats = list(await list_cats())
            except Exception:
                cats = []
        if not cats and live_id:
            get_cart = getattr(client, "get_cart", None)
            if callable(get_cart):
                try:
                    items = await get_cart(live_id)
                    cats = sorted({i.category for i in items if getattr(i, "category", None)})
                except Exception:
                    cats = []
        return cats

    async def _classify_intent(
        self,
        text: str,
        session_row: ChatSession,
        active_state: dict[str, Any] | None,
        prefs: BuyerPreferences,
        *,
        available_categories: list[Any] | None = None,
    ) -> ChatTurnIntent:
        llm = self._get_llm()
        if llm is None:
            return _fallback_intent(text, active_state=active_state)
        ctx_summary = (
            f"Ngữ cảnh trang: liveId={(session_row.context or {}).get('liveId')}, shopId={(session_row.context or {}).get('shopId')}\n"
            f"Bản nháp hiện tại: {session_row.draft or {}}\n"
            f"Task đang chạy: {active_state.get('status') if active_state else 'không có'}\n"
            f"Hồ sơ người mua: KOC yêu thích={len(prefs.favorite_creators)}, "
            f"ngành hàng={prefs.preferred_categories}, "
            f"ngân sách mặc định={prefs.default_max_total_vnd}, "
            f"thanh toán={prefs.preferred_payment_method}, "
            f"thông số={prefs.preferred_specs}\n"
            f"Tin nhắn người mua: {text}"
        )
        system_prompt = _build_chat_intent_system(available_categories)
        res = await llm.json(CHAT_INTENT_PROMPT_ID, system_prompt, ctx_summary, ChatTurnIntent)
        if res is None:
            return _fallback_intent(text, active_state=active_state)
        if res.budget_vnd is None and res.intent not in ("discover_products", "configure_or_hunt"):
            moneys = extract_money_amounts_vnd(text)
            if moneys:
                res = res.model_copy(update={"budget_vnd": moneys[0]})
        return res

    # ---- Discovery & Recommendation Helpers ------------------------------

    async def _do_view_preferences(self, session_id: str, prefs: BuyerPreferences) -> dict[str, Any]:
        has_any = bool(
            prefs.preferred_categories
            or prefs.default_max_total_vnd
            or prefs.preferred_specs
            or prefs.favorite_creators
            or prefs.preferred_payment_method == "MoMo"
            or prefs.default_close_mode == "auto_order"
            or (prefs.learned_stats or {}).get("totalOrders")
        )
        if not has_any:
            return await self.append_message(
                session_id,
                "assistant",
                "Bạn chưa lưu hồ sơ mua sắm cá nhân. Bạn có thể nhắn ví dụ: "
                "\"Nhớ giúp mình hay mặc size M, thích đồ gia dụng, ngân sách tầm 1 triệu, ưu tiên Ví MoMo\" "
                "hoặc chỉnh trực tiếp trong mục **Cá nhân hóa** ở bảng bên phải.",
                cards=[_profile_card(prefs)],
            )
        return await self.append_message(
            session_id,
            "assistant",
            "Đây là hồ sơ mua sắm mình đang ghi nhớ để ưu tiên gợi ý và đưa nút chọn nhanh giúp bạn:",
            cards=[_profile_card(prefs)],
        )

    async def _do_update_preferences(
        self,
        session_id: str,
        account_id: str,
        text: str,
        intent: ChatTurnIntent,
    ) -> dict[str, Any]:
        extracted = _extract_preference_patch(text)
        patch: dict[str, Any] = {}
        if _needs_choice_confirmation(text, extracted, intent):
            prefs = await self.get_preferences(account_id)
            return await self.append_message(
                session_id, "assistant",
                "Mình chưa thay đổi hồ sơ. Bạn chọn chế độ “hỏi trước” hay “tự động đặt”, "
                "và muốn thanh toán bằng COD hay MoMo?",
                cards=[_profile_card(prefs)],
            )
        cats = list(dict.fromkeys([*(intent.preferred_categories or []), *(extracted.get("preferred_categories") or [])]))
        if cats:
            patch["preferred_categories"] = cats
        budget = intent.budget_vnd or extracted.get("default_max_total_vnd")
        if budget:
            patch["default_max_total_vnd"] = budget
        pm = intent.preferred_payment_method or extracted.get("preferred_payment_method")
        if pm:
            patch["preferred_payment_method"] = pm
        if intent.close_mode or extracted.get("default_close_mode"):
            patch["default_close_mode"] = intent.close_mode or extracted.get("default_close_mode")
        specs = {**(extracted.get("preferred_specs") or {}), **(intent.preferred_specs or {})}
        for s in intent.specs or []:
            if s.key in KNOWN_SPEC_KEYS:
                specs[s.key] = s.value
        if specs:
            patch["preferred_specs"] = specs
        if intent.style_notes:
            patch["style_notes"] = list(intent.style_notes)

        if not patch:
            prefs = await self.get_preferences(account_id)
            return await self.append_message(
                session_id,
                "assistant",
                "Mình chưa nhận diện được thông tin cần lưu. Bạn thử nhắn rõ hơn, ví dụ: "
                "\"Nhớ giúp mình mặc size M, ngân sách dưới 1 triệu, ưu tiên Ví MoMo, thích thời trang\" nhé.",
                cards=[_profile_card(prefs)],
            )

        updated = await self.update_preferences(account_id, patch, merge=True)
        return await self.append_message(
            session_id,
            "assistant",
            "Đã cập nhật hồ sơ mua sắm của bạn! Từ giờ mình sẽ ưu tiên sản phẩm hợp gu và hiện nút gợi ý nhanh để bạn bấm chọn khi cần:",
            cards=[_profile_card(updated)],
        )

    async def _do_discover_lives(
        self,
        session_id: str,
        client: Any,
        prefs: BuyerPreferences,
        *,
        status: str = "live",
        shop_id: str | None = None,
        host_id: str | None = None,
        q: str | None = None,
        favorite_only: bool = False,
    ) -> dict[str, Any]:
        lives = await client.list_lives(status=status, shop_id=shop_id, host_id=host_id, q=q, limit=20)
        ranked = rank_lives(lives, prefs.favorite_creators, query=q, favorite_only=favorite_only, preferences=prefs)
        if not ranked:
            if status == "live":
                msg = "Hiện chưa có phiên nào đang phát."
            elif status == "scheduled":
                msg = "Hiện chưa có lịch phát phù hợp."
            else:
                msg = "Hiện chưa có phiên live hoặc lịch phát phù hợp."
            if favorite_only:
                msg = "Chưa có kết quả từ các kênh bạn yêu thích."
            return await self.append_message(session_id, "assistant", msg)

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
        all_lives = await client.list_lives(status="live", limit=15)
        seen = {lv.live_id for lv in lives}
        for lv in all_lives:
            if lv.live_id not in seen:
                lives.append(lv)

        recs = await recommend_products_in_lives(
            client, lives, prefs.favorite_creators,
            query=query, max_total_vnd=max_total_vnd, hunt=False, preferences=prefs,
        )
        if not recs:
            return await self.append_message(
                session_id, "assistant",
                "Chưa thấy sản phẩm nào khớp trong các live hiện tại. Bạn xem toàn bộ lịch live sắp phát để chọn kênh nhé:",
                actions=[{"label": "🔴 Xem tất cả live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}}],
            )
        cards = [_product_card(r.item, r.live, is_favorite=r.is_favorite_creator, reasons=r.match_reasons) for r in recs[:6]]
        budget_txt = f" (giá hiện tại ≤ {money(max_total_vnd)})" if max_total_vnd is not None else ""
        q_txt = f" cho “{query}”" if query else ""
        pers_note = " (cá nhân hóa theo hồ sơ & KOC yêu thích của bạn)" if (prefs.favorite_creators or prefs.preferred_categories or prefs.preferred_specs or prefs.default_max_total_vnd) else ""
        return await self.append_message(
            session_id, "assistant",
            f"Mình gợi ý **{len(cards)} sản phẩm** phù hợp nhất{q_txt}{budget_txt}{pers_note}. Chọn **Săn đích danh** vào món bạn ưng nhé:",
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
        *,
        available_categories: list[Any] | None = None,
    ) -> dict[str, Any]:
        sid = session_row.session_id
        # Reuse structured fields proposed by the chat action planner directly (1 LLM call);
        # only invoke parse_request_flexible when the proposal came from the offline fallback or lacked specs/category.
        has_structured = bool(intent.specs or intent.soft or intent.category or intent.custom_notes
                              or intent.quantity or intent.product_objectives or intent.new_mission)
        if has_structured:
            buyer_facts = grounded_candidates(text, intent.buyer_facts)
            unresolved = intent.unresolved_requirements
            parsed_query = (intent.query or text).strip()
            parsed_category = intent.category
            parsed_specs = intent.specs
            parsed_soft = intent.soft
            parsed_notes = intent.custom_notes
            parsed_budget = intent.budget_vnd
            parsed_qty = intent.quantity
        else:
            parsed = await parse_request_flexible(
                self._get_llm(),
                text,
                intent.budget_vnd,
                available_categories=available_categories,
            )
            if len(set(parsed.product_objectives)) > 1:
                return await self.append_message(sid, "assistant", "Bạn muốn săn món nào trước: "
                                                 + ", ".join(parsed.product_objectives) + "?")
            buyer_facts = [*grounded_candidates(text, intent.buyer_facts), *parsed.buyer_facts]
            unresolved = parsed.unresolved_requirements
            parsed_query = parsed.product_query
            parsed_category = parsed.category
            parsed_specs = parsed.specs
            parsed_soft = parsed.soft
            parsed_notes = parsed.custom_notes
            parsed_budget = parsed.max_total_vnd
            parsed_qty = parsed.quantity

        if intent.new_mission:
            draft = {k: draft[k] for k in ("liveId", "shopId", "liveTitle", "liveStatus") if k in draft}
        _clean_draft_prices(draft)
        # Everything the buyer said for this mission; hard specs must be grounded in it.
        mission_texts = draft.get("requestTexts") or ([draft["text"]] if draft.get("text") else [])
        draft["requestTexts"] = [*mission_texts, text][-12:]
        facts = {f["fact_id"]: f for f in draft.get("buyerFacts", [])}
        facts.update({f.fact_id: f.model_dump() for f in buyer_facts})
        # One fact per quote, and none whose quote is inside another ("đi làm" in "để đi làm").
        by_quote: dict[str, dict] = {}
        for f in facts.values():
            by_quote.setdefault(" ".join(_words(f.get("quote") or "")), f)
        draft["buyerFacts"] = [f for q, f in by_quote.items()
                               if not any(q != o and f" {q} " in f" {o} " for o in by_quote)][-32:]
        # New entries were grounded in this message; drafts saved before that check get the content filter.
        earlier = draft.get("unresolvedRequirements", [])
        earlier = [r for r in earlier if r == PRICE_CLARIFICATION] + product_requirements(earlier, "", draft.get("productQuery") or "")
        draft["unresolvedRequirements"] = list(dict.fromkeys([*earlier, *unresolved]))
        # Merge new info into ongoing draft
        if parsed_query and not draft.get("targetLiveProductId"):
            draft["productQuery"] = parsed_query
        if parsed_category and not draft.get("targetLiveProductId"):
            draft["category"] = parsed_category
        merged = list(draft.get("specs") or [])
        for spec in parsed_specs:
            clause = spec.model_dump(mode="json", by_alias=True)
            if clause not in merged:
                merged.append(clause)
        said = "\n".join(draft["requestTexts"])
        draft["specs"] = [s for s in merged if spec_grounded(SpecConstraint.model_validate(s), said)]
        if parsed_soft:
            draft["soft"] = [s.model_dump(mode="json", by_alias=True) for s in parsed_soft]
        notes = product_requirements([*(draft.get("customNotes") or []), *parsed_notes], "", draft.get("productQuery") or "")
        if notes != (draft.get("customNotes") or []):
            draft["customNotes"] = notes
            draft["customNotesAcknowledged"] = False
        total, unit = price_limits(text, parsed_budget)
        if total is not None or unit is not None:
            draft["priceLimitsNormalized"] = True
        if total is not None:
            draft["maxTotalVnd"] = total
        if unit is not None:
            draft["maxUnitPriceVnd"] = unit
        if parsed_qty:
            draft["quantity"] = parsed_qty
        if intent.close_mode or (mode := _requested_close_mode(text)):
            draft["closeMode"] = intent.close_mode or mode
        if not draft.get("liveId") and (session_row.context or {}).get("liveId"):
            draft["liveId"] = session_row.context["liveId"]

        # Never silently mutate draft from saved profile; build an opt-in 1-click suggestion button instead.
        pref_suggestion = _build_profile_suggestion_action(prefs, draft, grant)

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
                all_lives = await client.list_lives(status="live", limit=15)
            except Exception:
                all_lives = []
            seen = {lv.live_id for lv in lives}
            for lv in all_lives:
                if lv.live_id not in seen:
                    lives.append(lv)

            recs = await recommend_products_in_lives(
                client, lives, prefs.favorite_creators, query=draft.get("productQuery"),
                max_total_vnd=draft.get("maxTotalVnd"), max_unit_price_vnd=draft.get("maxUnitPriceVnd"),
                quantity=draft.get("quantity") or 1,
                hunt=intent.intent == "configure_or_hunt", preferences=prefs,
            )
            if recs:
                cards = [_product_card(r.item, r.live, is_favorite=r.is_favorite_creator, reasons=r.match_reasons) for r in recs[:5]]
                actions: list[dict[str, Any]] = []
                if pref_suggestion is not None:
                    actions.append(pref_suggestion)
                if draft.get("liveId") and draft.get("maxTotalVnd"):
                    actions.append({
                        "label": "🚀 Săn theo tiêu chí trong live này",
                        "style": "ghost",
                        "actionType": "review_hunt",
                        "payload": {},
                    })
                budget_part = f" (ngân sách ≤ {money(draft['maxTotalVnd'])})" if draft.get("maxTotalVnd") else ""
                return await self.append_message(
                    sid, "assistant",
                    f"Mình tìm thấy **{len(cards)} sản phẩm** cho yêu cầu “{draft.get('productQuery')}”{budget_part}. Bạn chọn **Săn đích danh** một mẫu bên dưới hoặc bấm gợi ý áp dụng hồ sơ nếu muốn nhé:",
                    cards=cards,
                    actions=actions,
                )

            if not draft.get("liveId"):
                no_match_actions: list[dict[str, Any]] = [
                    {"label": "🔴 Xem live & lịch phát", "style": "primary", "actionType": "discover_lives", "payload": {"status": "live,scheduled"}}
                ]
                if pref_suggestion is not None:
                    no_match_actions.append(pref_suggestion)
                return await self.append_message(
                    sid, "assistant",
                    f"Mình đã ghi nhận yêu cầu “{draft.get('productQuery')}”, nhưng chưa thấy món nào khớp trong các live hiện tại. Bạn muốn xem danh sách live & lịch sắp phát không?",
                    actions=no_match_actions,
                )

        return await self._reply_draft_summary(
            sid, draft, grant,
            prefix="Mình đã cập nhật yêu cầu săn deal của bạn:",
            prefs=prefs,
        )

    async def _reply_draft_summary(
        self,
        session_id: str,
        draft: dict[str, Any],
        grant: Grant,
        *,
        prefix: str,
        prefs: BuyerPreferences | None = None,
    ) -> dict[str, Any]:
        budget = draft.get("maxTotalVnd")
        item_price = int(draft.get("itemPrice") or 0)
        actions: list[dict[str, Any]] = []
        pref_suggestion = _build_profile_suggestion_action(prefs, draft, grant) if prefs is not None else None

        if not budget:
            if pref_suggestion is not None:
                actions.append(pref_suggestion)
            presets = [500_000, 1_000_000, 1_500_000, 2_000_000]
            if item_price > 0:
                presets = sorted({max(100_000, item_price - 100_000), item_price + 20_000, item_price + 100_000})
            for p in presets[:3]:
                if prefs and prefs.default_max_total_vnd == p and pref_suggestion is not None:
                    continue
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
            {"label": start_label + (" · tự đặt COD" if mode == "auto_order" else " · xác nhận trước"),
             "style": "primary", "actionType": "start_hunt",
             "payload": {"permissions": {"askSeller": True, "placeOrder": True}, "paymentMethod": "COD", "draftSignature": _draft_signature(draft)}},
            {"label": alt_label, "style": "ghost", "actionType": "set_close_mode", "payload": {"closeMode": alt_mode}},
        ]
        methods = getattr(self.runtime, "supported_payment_methods", lambda limits: ["COD"])(grant.limits)
        if mode == "auto_order" and "MoMo" in methods:
            actions.append({"label": f"Tự đặt và thanh toán MoMo demo ≤ {money(budget)} trong 60 phút",
                            "actionType": "start_hunt", "style": "ghost",
                            "payload": {"permissions": {"askSeller": True, "placeOrder": True}, "paymentMethod": "MoMo", "draftSignature": _draft_signature(draft)}})
        if pref_suggestion is not None:
            actions.append(pref_suggestion)
        if prefs and prefs.default_max_total_vnd and prefs.default_max_total_vnd != budget:
            cap = grant.limits.get("maxOrderTotalVnd") if isinstance(grant.limits, dict) else None
            pref_b = min(prefs.default_max_total_vnd, int(cap)) if cap else prefs.default_max_total_vnd
            if pref_b > 0 and pref_b != budget:
                actions.append({
                    "label": f"Dùng ngân sách quen thuộc ≤ {money(pref_b)}",
                    "style": "ghost",
                    "actionType": "set_budget",
                    "payload": {"maxTotalVnd": pref_b},
                })
        if item_price > 0 and budget != item_price - 100_000 and item_price > 200_000:
            lower = item_price - 100_000
            actions.append({"label": f"Săn rẻ hơn ≤ {money(lower)}", "style": "ghost", "actionType": "set_budget", "payload": {"maxTotalVnd": lower}})
        actions.append({"label": "Chọn món khác", "style": "ghost", "actionType": "reset_draft", "payload": {}})

        topics = list(dict.fromkeys(
            ATTRIBUTES[s["key"]].label for s in draft.get("specs") or [] if s.get("key") in ATTRIBUTES
        ))
        plan = ("Nếu giỏ live thiếu thông tin, mình sẽ hỏi shop " + ", ".join(topics) + ". ") if topics else ""
        sharing = "Mo:Live có thể chia sẻ nhu cầu dùng và sở thích sản phẩm bạn đã nêu với shop trong nhiệm vụ này."
        if "live.comment" not in grant.scopes or grant.limits.get("maxCommentsPerLivePerMinute") == 0:
            plan = ""
            sharing = ("Kết nối hiện tại chưa cho phép bình luận. Để Mo:Live hỏi shop, hãy cập nhật quyền "
                       "gửi bình luận và đặt giới hạn ít nhất 1 bình luận mỗi phút trên LiveHunt.")
        return await self.append_message(
            session_id, "assistant",
            f"{prefix} {plan}Bạn có thể nhắn thêm điều kiện trước khi bắt đầu. "
            f"{sharing} Ngân sách được giữ riêng. Quyền đặt đơn theo chế độ đã chọn, tối đa {money(budget)} trong 60 phút.",
            cards=[_draft_card(draft)],
            actions=actions,
        )

    async def _start_hunt_from_draft(
        self,
        session_row: ChatSession,
        draft: dict[str, Any],
        grant: Grant,
        client: Any,
        *,
        acknowledge_custom_notes: bool = False,
        consent: dict | None = None, payment_method: str | None = None,
    ) -> dict[str, Any]:
        sid = session_row.session_id
        live_id = draft.get("liveId") or (session_row.context or {}).get("liveId")
        if not live_id:
            return await self.append_message(
                sid, "assistant",
                "Bạn cần chọn một phiên live trước khi bắt đầu săn deal nhé!",
                actions=[{"label": "🔴 Chọn phiên live", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )
        _clean_draft_prices(draft)
        max_total = draft.get("maxTotalVnd")
        if not isinstance(max_total, int) or max_total <= 0:
            return await self._reply_draft_summary(sid, draft, grant, prefix="Mình cần ngân sách tối đa trước khi bắt đầu:")

        grant_cap = grant.limits.get("maxOrderTotalVnd")
        if grant_cap is not None and max_total > int(grant_cap):
            return await self.append_message(
                sid, "assistant",
                f"Giá tối đa {money(max_total)} vượt giới hạn kết nối ({money(int(grant_cap))}). Bạn giảm ngân sách xuống ≤ {money(int(grant_cap))} nhé.",
            )

        custom_notes = [str(n).strip() for n in (draft.get("customNotes") or []) if str(n).strip()]
        if custom_notes and not acknowledge_custom_notes and not draft.get("customNotesAcknowledged"):
            notes_str = ", ".join(custom_notes)
            return await self.append_message(
                sid,
                "assistant",
                f"Lưu ý: Agent hiện chưa hỗ trợ tự động kiểm chứng điều kiện **{notes_str}** "
                "(chỉ tự kiểm được: dung tích, bảo hành, công suất, màu sắc, size, dung lượng lưu trữ, cân nặng). "
                "Bạn có muốn mình tiếp tục săn theo các tiêu chí còn lại và **luôn hỏi xác nhận trước khi đặt** để bạn tự kiểm tra phần này không?",
                actions=[
                    {
                        "label": "Vẫn săn (hỏi xác nhận trước khi đặt)",
                        "style": "primary",
                        "actionType": "start_hunt",
                        "payload": {"acknowledgeCustomNotes": True, "permissions": consent or {},
                                    "paymentMethod": payment_method, "draftSignature": _draft_signature(draft)},
                    },
                    {
                        "label": "Đổi yêu cầu",
                        "style": "ghost",
                        "actionType": "reset_draft",
                        "payload": {},
                    },
                ],
            )

        live = await client.get_live(live_id)
        if live.status == "ended":
            return await self.append_message(
                sid, "assistant",
                f"Phiên live **{live.title}** đã kết thúc rồi. Bạn chọn phiên live khác đang phát hoặc sắp phát nhé!",
                actions=[{"label": "🔴 Xem live khác", "style": "primary", "actionType": "discover_lives", "payload": {}}],
            )

        # A target picked in another live names a live product that is not in this one: use the same product here.
        target_lp = draft.get("targetLiveProductId")
        if target_lp:
            try:
                cart = await client.get_cart(live.live_id)
            except Exception:
                cart = []
            if cart and target_lp not in {i.live_product_id for i in cart}:
                target_lp = next((i.live_product_id for i in cart if i.product_id == draft.get("targetProductId")), None)

        close_mode = draft.get("closeMode") or "confirm_first"
        consent = consent if isinstance(consent, dict) else {}
        perms = Permissions(
            ask_seller=consent.get("askSeller") is True and "live.comment" in grant.scopes,
            add_to_cart=consent.get("addToCart") is True and "cart.write" in grant.scopes,
            place_order=consent.get("placeOrder") is True and "order" in grant.scopes,
            claim_voucher=consent.get("claimVoucher") is True and "voucher.claim" in grant.scopes,
        )
        delegation = None
        if close_mode == "auto_order" and perms.place_order and not custom_notes:
            supported = getattr(self.runtime, "supported_payment_methods", lambda limits: ["COD"])(grant.limits)
            if payment_method not in supported:
                return await self._reply_draft_summary(sid, draft, grant, prefix="Chọn phương thức thanh toán để ủy quyền săn deal.")
            delegation = PaymentDelegation(method=payment_method, max_amount_vnd=max_total,
                                           expires_at=datetime.now(UTC) + timedelta(minutes=60))
        # Never allow auto_order when unverified customNotes exist or place_order is missing
        if close_mode == "auto_order" and (not perms.place_order or custom_notes):
            close_mode = "confirm_first"

        specs = [SpecConstraint.model_validate(s) for s in (draft.get("specs") or [])]
        soft = [SpecConstraint.model_validate(s) for s in (draft.get("soft") or [])]
        query = (draft.get("productQuery") or draft.get("targetProductName") or "sản phẩm").strip()

        # A retry of the same delegation, even after checkout, refers to the same mission.
        mission_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{grant.id}/{sid}/{_draft_signature(draft)}") if delegation else uuid.uuid4()
        task = ShoppingTask(
            task_id=f"task_{mission_id.hex}",
            live_id=live.live_id,
            shop_id=live.shop_id,
            product=ProductQuery(
                query=query,
                category=draft.get("category"),
                target_live_product_id=target_lp,
                target_product_id=draft.get("targetProductId"),
            ),
            # A chat mission talks with the seller throughout the live; comment rate is still capped by the grant.
            limits=Limits(max_questions=6, max_mission_questions=8),
            payment_delegation=delegation,
            deadline_at=delegation.expires_at if delegation else max(datetime.now(UTC), live.scheduled_start_time or datetime.now(UTC)) + timedelta(minutes=60),
            buyer_facts=draft.get("buyerFacts", []),
            unresolved_requirements=[r for r in draft.get("unresolvedRequirements", []) if r == PRICE_CLARIFICATION]
            + product_requirements(draft.get("unresolvedRequirements", []), "", query),
            hard=HardConstraints(max_total_vnd=max_total, max_unit_price_vnd=draft.get("maxUnitPriceVnd"), specs=specs),
            soft=soft,
            quantity=int(draft.get("quantity") or 1),
            close_mode=close_mode,
            permissions=perms,
            interactive_mode=True,
        )
        authorize_context(task)
        stored = task.model_dump(mode="json", by_alias=True) | {
            "clarifications": [],
            "customNotes": custom_notes,
            "liveUrl": f"/live/{live.live_id}",
            "text": draft.get("text") or query,
        }
        initial_status = "SCHEDULED" if live.status == "scheduled" else "WATCHING"

        async with self.db.start_lock:
            # Enforce 1 running task per account cleanly
            async with self.db.session() as s:
                current = await s.get(Grant, grant.id)
                if current is None or current.session_version != grant.session_version:
                    raise ApiError(401, "NOT_CONNECTED", "Phiên kết nối đã thay đổi")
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
                if (st or {}).get("status", other.status) not in NOT_RUNNING:
                    return await self.append_message(
                        sid, "assistant",
                        "Tài khoản đang có một phiên săn deal đang chạy. Bạn muốn dừng phiên cũ trước để săn món mới không?",
                        actions=[{"label": "⏹️ Dừng phiên đang chạy", "style": "ghost", "actionType": "stop_task", "payload": {"taskId": other.task_id}}],
                    )

            async with self.db.session.begin() as s:
                statement = insert(Task).values(task_id=task.task_id, grant_id=grant.id, task=stored, status=initial_status)
                created = (await s.execute(statement.on_conflict_do_nothing(
                    index_elements=[Task.task_id]).returning(Task.task_id))).scalar_one_or_none()
            if created is None:
                return await self.append_message(sid, "assistant", "Ủy quyền này đã được dùng cho phiên săn trước.",
                                                 task_id=task.task_id)

            try:
                await self.runtime.start(task, grant.id, None)
            except ApiError as err:
                async with self.db.session.begin() as s:
                    row = await s.get(Task, task.task_id)
                    if row is not None:
                        row.status = "ENDED"
                return await self.append_message(sid, "assistant", f"Chưa thể bắt đầu săn deal: {err.message}")

        await self._save_draft(sid, draft, active_task_id=task.task_id)
        try:
            await self.learn_from_hunt(
                grant.account_id,
                category=draft.get("category"),
                query=query,
                budget_vnd=max_total,
            )
        except Exception:
            log.debug("learn_from_hunt failed for task %s", task.task_id, exc_info=True)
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
