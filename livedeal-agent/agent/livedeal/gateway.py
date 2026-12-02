"""ToolGateway (permissions, limits, dedup, stopped-check) and AI Question Composer with code guardrails (spec 8.5, 8.7)."""
import math
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from livedeal.constraints import _words
from livedeal.llm import LlmCallMeter, LlmProtocol, call_llm_json
from livedeal.models import CartItem, Offer, Question, ShoppingTask, TaskState, WorldModel
from livedeal.perception import _item_model_codes, _norm_plain, extract_numbers_from_quote
from livedeal.platform_client import PlatformError

ASK_SELLER_PROMPT_ID = "ask_seller_v1"
MAX_LLM_CALLS_PER_TURN = 4
QuestionIntent = Literal["ask", "clarify", "reask_with_name"]

ATTRIBUTE_LABEL: dict[str, str] = {
    "capacity_liter": "dung tích bao nhiêu lít",
    "warranty_months": "bảo hành mấy tháng",
    "power_w": "công suất bao nhiêu W",
    "color": "có màu gì",
    "size": "có size nào",
    "storage_gb": "dung lượng bao nhiêu GB",
    "weight_kg": "nặng bao nhiêu kg",
}

ATTRIBUTE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "capacity_liter": ("lit", "dung tich"),
    "warranty_months": ("bao hanh", "thang"),
    "power_w": ("cong suat", "oat", "watt", "w"),
    "color": ("mau",),
    "size": ("size", "co", "kich co", "kich thuoc"),
    "storage_gb": ("dung luong", "bo nho", "gb"),
    "weight_kg": ("nang", "khoi luong", "can nang", "kg", "ky"),
}

ASK_SELLER_SYSTEM = """Bạn viết MỘT câu bình luận ngắn gọn, lịch sự bằng tiếng Việt để hỏi người bán livestream về thông số bị thiếu của sản phẩm.
Quy tắc bắt buộc:
- Phải nêu rõ tên (hoặc mã) sản phẩm được cung cấp.
- Chỉ hỏi đúng các thông số được yêu cầu.
- Độ dài 10 đến 150 ký tự.
- KHÔNG nhắc bất kỳ số tiền, giá cả, số điện thoại, đường link nào.
- KHÔNG chứa từ khóa giao dịch như "mua", "đặt", "chốt", "chuyển khoản".
- Nếu kiểu hỏi là "clarify": yêu cầu người bán nói rõ con số chính xác, TUYỆT ĐỐI KHÔNG gợi ý hay nhắc lại con số nào.
- Nếu kiểu hỏi là "reask_with_name": nhấn mạnh rõ tên/mã sản phẩm để tránh nhầm với món khác."""

_MONEY_RE = re.compile(
    r"(?:\d+\s*(?:triệu|trieu|tr)\s*\d+|\d+(?:[.,]\d+)?\s*(?:k|nghìn|nghin|ngàn|ngan|triệu|trieu|tr|vnd|đồng|dong|đ)(?![a-zA-ZÀ-ỹ]))",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<!\d)(?:\d[\s.-]?){9,11}(?!\d)")
_LINK_RE = re.compile(r"(?:https?://|www\.|\b[a-z0-9-]+\.(?:com|vn|net|org|io)\b)", re.IGNORECASE)
_FORBIDDEN_ACTION_RE = re.compile(r"\b(?:mua|dat hang|dat|chot|chuyen khoan)\b")

# Only a refusal named here proves no order exists. Anything else (a proxy's 408, an unmapped 4xx, a 5xx)
# may hide a committed order, so the same operation id is looked up and resent.
RETRYABLE_REFUSALS = frozenset({"PRICE_CHANGED", "OUT_OF_STOCK", "VOUCHER_INVALID", "VOUCHER_EXHAUSTED"})
FINAL_REFUSALS = frozenset({
    "LIVE_ENDED",
    "NO_DEFAULT_ADDRESS",
    "LIMIT_EXCEEDED",
    "PAYMENT_NOT_ALLOWED",
    "SCOPE_MISSING",
    "GRANT_INVALID",
    "GRANT_REVOKED",
    "GRANT_EXPIRED",
    "INVALID_REQUEST",
    "IDEMPOTENCY_KEY_REQUIRED",
    "IDEMPOTENCY_KEY_REUSED",
    "NOT_FOUND",
})


class ActionResult(BaseModel):
    status: Literal["SUCCESS", "PENDING", "REJECTED", "TRANSIENT_ERROR", "UNSUPPORTED"]
    code: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    retry_after_s: int | None = None


class _ComposedQuestion(BaseModel):
    question: str


def _normalize_attrs(attribute: str | list[str]) -> list[str]:
    if isinstance(attribute, str):
        return [attribute]
    return [a for a in attribute if a][:2]


def fallback_question(
    item: CartItem,
    attribute: str | list[str],
    *,
    intent: QuestionIntent = "ask",
) -> str:
    attrs = _normalize_attrs(attribute)
    labels = [ATTRIBUTE_LABEL.get(a, a) for a in attrs]
    joined = " và ".join(labels) if len(labels) > 1 else labels[0]
    if intent == "clarify":
        return f"Shop ơi, cho mình hỏi chính xác {item.name} {joined} ạ?"
    if intent == "reask_with_name":
        return f"Shop ơi, cho mình hỏi lại riêng mẫu {item.name} {joined} ạ?"
    return f"Shop ơi, {item.name} {joined} ạ?"


def _strip_item_identity(text: str, item: CartItem) -> str:
    """Removes the item's own name/model codes so clarify checks only detect value-suggesting numbers."""
    stripped = text
    if item.name:
        stripped = re.sub(re.escape(item.name), " ", stripped, flags=re.IGNORECASE)
    for code in _item_model_codes(item):
        parts = code.split()
        if len(parts) == 2:
            stripped = re.sub(rf"\b{re.escape(parts[0])}[-\s]?{re.escape(parts[1])}\b", " ", stripped, flags=re.IGNORECASE)
        elif code:
            stripped = re.sub(rf"\b{re.escape(code)}\b", " ", stripped, flags=re.IGNORECASE)
    return stripped


def _contains_product_name(plain_text: str, item: CartItem) -> bool:
    padded = f" {plain_text} "
    compact = re.sub(r"\s+", "", plain_text)
    full_name = _norm_plain(item.name)
    if full_name and f" {full_name} " in padded:
        return True
    codes = _item_model_codes(item)
    if codes:
        return any((f" {c} " in padded) or (" " not in c and c in compact) for c in codes)
    name_words = _words(item.name)
    if len(name_words) >= 2:
        prefix = " ".join(name_words[: min(3, len(name_words))])
        return f" {prefix} " in padded
    return bool(name_words) and f" {name_words[0]} " in padded


def question_allowed(
    text: str,
    item: CartItem,
    attribute: str | list[str],
    *,
    intent: QuestionIntent = "ask",
) -> bool:
    """Deterministic safety and relevance filter for AI-composed seller questions (spec 8.7)."""
    cleaned = text.strip()
    if not (10 <= len(cleaned) <= 150):
        return False
    if _MONEY_RE.search(cleaned):
        return False
    if _PHONE_RE.search(cleaned):
        return False
    if _LINK_RE.search(cleaned):
        return False

    plain = _norm_plain(cleaned)
    if _FORBIDDEN_ACTION_RE.search(plain):
        return False
    if not _contains_product_name(plain, item):
        return False

    if intent == "clarify":
        # Clarify must ask the seller to state the exact number — never suggest or echo a value.
        outside_name = _strip_item_identity(cleaned, item)
        if extract_numbers_from_quote(outside_name):
            return False

    for attr in _normalize_attrs(attribute):
        keywords = ATTRIBUTE_KEYWORDS.get(attr)
        if keywords:
            if not any(re.search(rf"\b{re.escape(kw)}\b", plain) for kw in keywords):
                return False
    return True


async def compose_question(
    llm: LlmProtocol | None,
    item: CartItem,
    attribute: str | list[str],
    recent_speech: list[str],
    *,
    intent: QuestionIntent = "ask",
    llm_calls: int = 0,
    max_llm_calls: int | None = None,
    before_request: Callable[[], bool] | None = None,
) -> tuple[str, str]:
    """Composes a seller question using ONLY item.name, attribute label(s), up to 2 recent seller utterances, and intent.

    Returns (question_text, source) where source is 'model' or 'fallback'.
    """
    attrs = _normalize_attrs(attribute)
    if llm is None or (max_llm_calls is not None and llm_calls >= max_llm_calls):
        return fallback_question(item, attrs, intent=intent), "fallback"

    labels = [ATTRIBUTE_LABEL.get(a, a) for a in attrs]
    label_text = " và ".join(labels) if len(labels) > 1 else labels[0]
    context_lines = [s.strip() for s in recent_speech[-2:] if s and s.strip()]
    user_lines = [
        f"Sản phẩm: {item.name}",
        f"Thông số cần hỏi: {label_text}",
        f"Kiểu hỏi: {intent}",
    ]
    if context_lines:
        user_lines.append("Lời người bán gần nhất:")
        for line in context_lines:
            user_lines.append(f"- {line}")

    res = await call_llm_json(
        llm,
        ASK_SELLER_PROMPT_ID,
        ASK_SELLER_SYSTEM,
        "\n".join(user_lines),
        _ComposedQuestion,
        before_request=before_request,
    )
    if res is not None and res.question and question_allowed(res.question, item, attrs, intent=intent):
        return res.question.strip(), "model"
    return fallback_question(item, attrs, intent=intent), "fallback"


class ToolGateway:
    """Stateless execution boundary enforcing stopped flag, permissions, limits, and idempotency keys."""

    def __init__(
        self,
        client: Any,
        llm: LlmProtocol | None = None,
        *,
        trace: Any = None,
        momo_provider: Any = None,
        allowed_payment_methods: set[str] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.client = client
        self.llm = llm
        self._trace = trace
        self.momo_provider = momo_provider
        self.allowed_payment_methods = set(allowed_payment_methods) if allowed_payment_methods is not None else None
        self._now = now

    async def _log(self, task_id: str, reason_code: str, data: dict[str, Any]) -> None:
        if self._trace is not None:
            try:
                await self._trace.log(task_id, "gateway", reason_code, [], data, None)
            except Exception:
                pass

    async def ask_seller(
        self,
        state: dict[str, Any],
        item: CartItem,
        attribute: str | list[str],
        *,
        intent: QuestionIntent = "ask",
        source_observation_id: str | None = None,
        budget_cls: Literal["P0", "P1"] = "P1",
    ) -> tuple[ActionResult, dict[str, Any]]:
        task: ShoppingTask = state["task"]
        if state.get("stopped"):
            return ActionResult(status="REJECTED", code="TASK_STOPPED"), {}
        if not task.permissions.ask_seller:
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}

        world: WorldModel = state.get("world") or WorldModel()
        allowed_unpinned = set(state.get("allowed_unpinned_ids") or [])
        is_targeted = (
            task.product.target_live_product_id == item.live_product_id
            or item.live_product_id in allowed_unpinned
        )
        if world.pinned != item.live_product_id and not is_targeted:
            return ActionResult(status="REJECTED", code="ITEM_NOT_PINNED"), {}

        attrs = _normalize_attrs(attribute)
        if not attrs:
            return ActionResult(status="REJECTED", code="NO_ATTRIBUTE"), {}

        questions: list[Question] = list(state.get("questions") or [])
        if len(questions) >= task.limits.max_questions:
            return ActionResult(status="REJECTED", code="MAX_QUESTIONS_REACHED"), {}

        def _q_attrs(q: Question) -> set[str]:
            return set(q.attributes) if q.attributes else {q.attribute}

        counts = {
            a: sum(1 for q in questions if q.live_product_id == item.live_product_id and a in _q_attrs(q))
            for a in attrs
        }
        if any(c >= 2 for c in counts.values()):
            return ActionResult(status="REJECTED", code="MAX_ATTRIBUTE_QUESTIONS"), {}

        now = self._now()
        if questions:
            last_q = max(questions, key=lambda q: q.asked_at)
            cooldown = (
                task.limits.question_cooldown_after_answer_s
                if last_q.status == "answered"
                else task.limits.question_cooldown_s
            )
            elapsed = (now - last_q.asked_at).total_seconds()
            if elapsed < cooldown:
                retry_s = max(1, math.ceil(cooldown - elapsed))
                return ActionResult(status="REJECTED", code="COOLDOWN_ACTIVE", retry_after_s=retry_s), {}

        llm_calls = int(state.get("llm_calls") or 0)
        turn_llm_calls = int(state.get("turn_llm_calls") or 0)
        budget = state.get("llm_budget")
        meter = LlmCallMeter(
            llm_calls=llm_calls,
            max_llm_calls=task.limits.max_llm_calls,
            turn_llm_calls=turn_llm_calls,
            max_turn_calls=MAX_LLM_CALLS_PER_TURN,
            budget=budget if budget else None,
            budget_cls=budget_cls,
        )
        can_use_llm = self.llm is not None and meter.can_spend()
        recent_speech = list(state.get("recent_speech") or [])[-2:]
        if can_use_llm:
            text, source = await compose_question(
                self.llm,
                item,
                attrs,
                recent_speech,
                intent=intent,
                llm_calls=llm_calls,
                max_llm_calls=task.limits.max_llm_calls,
                before_request=meter.try_spend,
            )
        else:
            text, source = fallback_question(item, attrs, intent=intent), "fallback"
        llm_patch: dict[str, Any] = {
            "llm_calls": meter.llm_calls,
            "turn_llm_calls": meter.turn_llm_calls,
        }
        if budget and meter.attempts > 0:
            llm_patch["llm_budget"] = meter.budget

        # Re-check stopped right before calling platform in case state changed
        if state.get("stopped"):
            return ActionResult(status="REJECTED", code="TASK_STOPPED"), {}

        primary_attr = attrs[0]
        attr_key = "+".join(attrs)
        n = max(counts.values()) + 1
        idem_key = f"ask:{task.task_id}:{item.live_product_id}:{attr_key}:{n}"
        try:
            resp = await self.client.post_comment(task.live_id, text, idem_key)
        except PlatformError as exc:
            status = "TRANSIENT_ERROR" if exc.code in ("RATE_LIMITED", "NETWORK_ERROR") or exc.status >= 500 else "REJECTED"
            await self._log(task.task_id, f"ASK_SELLER_{status}", {"code": exc.code, "source": source, "attribute": primary_attr, "attributes": attrs, "intent": intent})
            return ActionResult(status=status, code=exc.code, data=exc.data), llm_patch

        question = Question(
            question_id=f"q_{uuid.uuid4().hex[:8]}",
            live_product_id=item.live_product_id,
            attribute=primary_attr,
            attributes=attrs,
            text=text,
            comment_id=resp.get("commentId"),
            asked_at=now,
            status="waiting",
            kind=intent,
            source_observation_id=source_observation_id,
        )
        await self._log(
            task.task_id,
            "ASK_SELLER_SENT",
            {
                "live_product_id": item.live_product_id,
                "attribute": primary_attr,
                "attributes": attrs,
                "intent": intent,
                "source": source,
                "text": text,
                "idem_key": idem_key,
            },
        )
        return (
            ActionResult(status="SUCCESS", data={"question": question.model_dump(mode="json"), "source": source, "comment": resp}),
            {"questions": [*questions, question], "status": TaskState.WAITING_REPLY, **llm_patch},
        )

    async def add_to_cart(self, state: dict[str, Any], item: CartItem) -> tuple[ActionResult, dict[str, Any]]:
        task: ShoppingTask = state["task"]
        if state.get("stopped"):
            return ActionResult(status="REJECTED", code="TASK_STOPPED"), {}
        if task.close_mode != "confirm_first":
            return ActionResult(status="REJECTED", code="ONLY_CONFIRM_FIRST"), {}
        if not task.permissions.add_to_cart:
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}

        counts = dict(state.get("cart_add_counts") or {})
        n = counts.get(item.live_product_id, 0) + 1
        idem_key = f"cart:{task.task_id}:{item.live_product_id}:{n}"
        try:
            resp = await self.client.add_to_cart(task.live_id, item.live_product_id, task.quantity, idem_key)
        except PlatformError as exc:
            status = "TRANSIENT_ERROR" if exc.code == "NETWORK_ERROR" or exc.status >= 500 else "REJECTED"
            await self._log(task.task_id, f"ADD_TO_CART_{status}", {"code": exc.code})
            return ActionResult(status=status, code=exc.code, data=exc.data), {}

        counts[item.live_product_id] = n
        added_ids = list(state.get("added_cart_item_ids") or [])
        if resp.get("added") is True and resp.get("cartItemId"):
            added_ids.append(resp["cartItemId"])
        await self._log(task.task_id, "ADD_TO_CART_OK", {"idem_key": idem_key, "added": resp.get("added")})
        return (
            ActionResult(status="SUCCESS", data=resp),
            {"added_cart_item_ids": added_ids, "cart_add_counts": counts},
        )

    async def remove_from_cart(self, state: dict[str, Any], item_id: str) -> tuple[ActionResult, dict[str, Any]]:
        task: ShoppingTask = state["task"]
        if state.get("stopped"):
            return ActionResult(status="REJECTED", code="TASK_STOPPED"), {}
        if not task.permissions.add_to_cart:
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}

        added_ids = list(state.get("added_cart_item_ids") or [])
        if item_id not in added_ids:
            return ActionResult(status="REJECTED", code="NOT_AGENT_CART_ITEM"), {}

        idem_key = f"uncart:{task.task_id}:{item_id}"
        try:
            resp = await self.client.remove_from_cart(task.live_id, item_id, idem_key)
        except PlatformError as exc:
            status = "TRANSIENT_ERROR" if exc.code == "NETWORK_ERROR" or exc.status >= 500 else "REJECTED"
            return ActionResult(status=status, code=exc.code, data=exc.data), {}

        remaining = [cid for cid in added_ids if cid != item_id]
        await self._log(task.task_id, "REMOVE_FROM_CART_OK", {"cart_item_id": item_id})
        return ActionResult(status="SUCCESS", data=resp), {"added_cart_item_ids": remaining}

    def prepare_order(
        self,
        state: dict[str, Any],
        offer: Offer,
        live_product_id: str | None = None,
        *,
        card_id: str | None = None,
        payment_method: str = "COD",
    ) -> dict[str, Any]:
        """Pure state transition recording pending_order BEFORE any payment or order network call (spec 8.2)."""
        task: ShoppingTask = state["task"]
        if state.get("stopped") or not task.permissions.place_order or state.get("order") is not None:
            return {}
        if state.get("pending_order") is not None:
            return {"status": TaskState.ORDERING}

        method = payment_method or "COD"
        if self.allowed_payment_methods is not None and method not in self.allowed_payment_methods:
            return {}
        if method == "MoMo" and self.momo_provider is None:
            return {}

        lp_id = live_product_id or (offer.quote.lines[0].live_product_id if offer.quote.lines else "")
        attempt = int(state.get("order_attempt") or 1)
        operation_id = f"order:{task.task_id}:{attempt}"
        request_body = {
            "live_id": task.live_id,
            "operation_id": operation_id,
            "items": [{"liveProductId": lp_id, "quantity": task.quantity}],
            "voucher_code": offer.voucher_code,
            "payment_method": method,
            "expected_total": offer.quote.total,
            "payment_transaction_id": None,
        }
        payment_state = (
            {
                "method": "COD",
                "status": "UNPAID",
                "transaction_id": None,
                "is_demo": False,
                "message": "Thanh toán khi nhận hàng (chưa thu tiền)",
            }
            if method == "COD"
            else {
                "method": "MoMo",
                "status": "INITIATING",
                "transaction_id": None,
                "is_demo": True,
                "message": "Đang khởi tạo giao dịch Ví MoMo...",
            }
        )
        return {
            "pending_order": {
                "operation_id": operation_id,
                "card_id": card_id,
                "payment_method": method,
                "expected_total": offer.quote.total,
                "request": request_body,
                "payment": payment_state,
                "created_at": self._now().isoformat(),
            },
            "last_payment_outcome": None,
            "status": TaskState.ORDERING,
        }

    async def send_order(self, state: dict[str, Any]) -> tuple[ActionResult, dict[str, Any]]:
        """Sends the exact previously checkpointed pending_order.request without rebuilding or double-charging."""
        task: ShoppingTask = state["task"]
        if state.get("stopped"):
            return ActionResult(status="REJECTED", code="TASK_STOPPED"), {}
        if not task.permissions.place_order:
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}
        if state.get("order") is not None:
            return ActionResult(status="REJECTED", code="ALREADY_ORDERED"), {}

        pending = state.get("pending_order")
        if not pending or "request" not in pending:
            return ActionResult(status="REJECTED", code="NO_PENDING_ORDER"), {}

        req = dict(pending["request"])
        method = req.get("payment_method") or pending.get("payment_method") or "COD"
        payment = dict(pending.get("payment") or {"method": method, "status": "UNPAID", "transaction_id": None, "is_demo": False})
        pending_changed = False
        updated_pending = pending

        def _card_still_valid() -> bool:
            c = state.get("card")
            if c is None:
                return False
            exp = c.expires_at if c.expires_at.tzinfo is not None else c.expires_at.replace(tzinfo=UTC)
            now_dt = self._now()
            now_utc = now_dt if now_dt.tzinfo is not None else now_dt.replace(tzinfo=UTC)
            return now_utc < exp

        # Step 1 (MoMo only): ensure demo payment succeeded at most once per operation_id before creating order
        if method == "MoMo":
            pay_status = payment.get("status")
            if pay_status == "PAID":
                # Already paid on an earlier attempt (e.g. order create timed out): NEVER charge a second time!
                if payment.get("transaction_id") and req.get("payment_transaction_id") != payment["transaction_id"]:
                    req["payment_transaction_id"] = payment["transaction_id"]
                    updated_pending = {**pending, "request": req, "payment": payment}
                    pending_changed = True
            elif pay_status in ("FAILED", "EXPIRED", "CANCELLED"):
                next_attempt = int(state.get("order_attempt") or 1) + 1
                keep_card = _card_still_valid()
                patch: dict[str, Any] = {
                    "order_attempt": next_attempt,
                    "pending_order": None,
                    "last_payment_outcome": payment,
                    "status": TaskState.AWAITING_CONFIRMATION if keep_card else TaskState.EVALUATING,
                }
                if not keep_card:
                    patch["card"] = None
                await self._log(task.task_id, f"MOMO_PAYMENT_{pay_status}", {"operation_id": req["operation_id"]})
                return ActionResult(status="REJECTED", code=f"MOMO_{pay_status}", data={"payment": payment}), patch
            else:
                if self.momo_provider is None:
                    next_attempt = int(state.get("order_attempt") or 1) + 1
                    keep_card = _card_still_valid()
                    patch = {
                        "order_attempt": next_attempt,
                        "pending_order": None,
                        "status": TaskState.AWAITING_CONFIRMATION if keep_card else TaskState.EVALUATING,
                    }
                    if not keep_card:
                        patch["card"] = None
                    return ActionResult(status="REJECTED", code="PAYMENT_NOT_ALLOWED"), patch

                if pay_status == "PENDING":
                    pay_res = await self.momo_provider.get_status(req["operation_id"])
                    if pay_res is None:
                        pay_res = await self.momo_provider.initiate(
                            operation_id=req["operation_id"],
                            amount=req["expected_total"],
                            card_id=pending.get("card_id"),
                        )
                else:
                    pay_res = await self.momo_provider.initiate(
                        operation_id=req["operation_id"],
                        amount=req["expected_total"],
                        card_id=pending.get("card_id"),
                    )

                payment = dict(pay_res)
                if payment.get("transaction_id"):
                    req["payment_transaction_id"] = payment["transaction_id"]
                updated_pending = {**pending, "request": req, "payment": payment}
                pending_changed = True

                if payment.get("status") == "PENDING":
                    await self._log(task.task_id, "MOMO_PAYMENT_PENDING", {"operation_id": req["operation_id"]})
                    return (
                        ActionResult(status="PENDING", code="MOMO_PENDING", data={"payment": payment}),
                        {"pending_order": updated_pending, "status": TaskState.ORDERING},
                    )
                if payment.get("status") in ("FAILED", "EXPIRED", "CANCELLED"):
                    st_name = str(payment["status"])
                    next_attempt = int(state.get("order_attempt") or 1) + 1
                    keep_card = _card_still_valid()
                    patch = {
                        "order_attempt": next_attempt,
                        "pending_order": None,
                        "last_payment_outcome": payment,
                        "status": TaskState.AWAITING_CONFIRMATION if keep_card else TaskState.EVALUATING,
                    }
                    if not keep_card:
                        patch["card"] = None
                    await self._log(task.task_id, f"MOMO_PAYMENT_{st_name}", {"operation_id": req["operation_id"]})
                    return ActionResult(status="REJECTED", code=f"MOMO_{st_name}", data={"payment": payment}), patch
                await self._log(
                    task.task_id,
                    "MOMO_PAYMENT_PAID",
                    {"operation_id": req["operation_id"], "transaction_id": payment.get("transaction_id")},
                )

        # Step 2: send order to platform (COD directly, or MoMo after PAID)
        try:
            call_kwargs: dict[str, Any] = {
                "operation_id": req["operation_id"],
                "items": req["items"],
                "voucher_code": req["voucher_code"],
                "payment_method": method,
                "expected_total": req["expected_total"],
            }
            if req.get("payment_transaction_id") is not None:
                call_kwargs["payment_transaction_id"] = req["payment_transaction_id"]
            order = await self.client.place_order(req["live_id"], **call_kwargs)
        except PlatformError as exc:
            terminal = exc.code in FINAL_REFUSALS
            if terminal or exc.code in RETRYABLE_REFUSALS:
                next_attempt = int(state.get("order_attempt") or 1) + 1
                patch = {
                    "order_attempt": next_attempt,
                    "pending_order": None,
                    "card": None,
                    "status": TaskState.ENDED if terminal else TaskState.EVALUATING,
                }
                if method == "MoMo" and payment.get("status") == "PAID":
                    patch["last_payment_outcome"] = {**payment, "order_error": exc.code}
                if terminal:
                    patch["stopped"] = True
                await self._log(task.task_id, "PLACE_ORDER_REJECTED", {"code": exc.code, "operation_id": req["operation_id"]})
                return ActionResult(status="REJECTED", code=exc.code, data=exc.data), patch

            # Unknown outcome (timeout/5xx/IN_PROGRESS): keep pending_order (including PAID payment!) & attempt unchanged!
            await self._log(
                task.task_id,
                "PLACE_ORDER_TRANSIENT",
                {"code": exc.code, "operation_id": req["operation_id"], "payment_status": payment.get("status")},
            )
            exc_data = exc.data if isinstance(exc.data, dict) else {}
            return (
                ActionResult(status="TRANSIENT_ERROR", code=exc.code, data={**exc_data, "payment": payment}),
                {"pending_order": updated_pending} if pending_changed else {},
            )

        order_dict = order.model_dump(by_alias=True, mode="json")
        if not order_dict.get("paymentMethod"):
            order_dict["paymentMethod"] = method
        if method == "COD" and not order_dict.get("paymentStatus"):
            order_dict["paymentStatus"] = "Pending"
        if order_dict.get("paymentTransactionId") is None and req.get("payment_transaction_id") is not None:
            order_dict["paymentTransactionId"] = req["payment_transaction_id"]
        await self._log(
            task.task_id,
            "PLACE_ORDER_SUCCESS",
            {
                "order_id": order.order_id,
                "operation_id": order.operation_id,
                "payment_method": order_dict.get("paymentMethod"),
                "payment_status": order_dict.get("paymentStatus"),
            },
        )
        return (
            ActionResult(status="SUCCESS", data=order_dict),
            {
                "order": order_dict,
                "pending_order": None,
                "card": None,
                "last_payment_outcome": None,
                "status": TaskState.ORDERED,
            },
        )

    async def place_order(
        self,
        state: dict[str, Any],
        offer: Offer,
        live_product_id: str | None = None,
        *,
        card_id: str | None = None,
        payment_method: str = "COD",
    ) -> tuple[ActionResult, dict[str, Any]]:
        if state.get("stopped"):
            return ActionResult(status="REJECTED", code="TASK_STOPPED"), {}
        task: ShoppingTask = state["task"]
        if not task.permissions.place_order:
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}
        prep_patch = self.prepare_order(
            state,
            offer,
            live_product_id,
            card_id=card_id,
            payment_method=payment_method,
        )
        if not prep_patch:
            return ActionResult(status="REJECTED", code="PAYMENT_NOT_ALLOWED"), {}
        merged = {**state, **prep_patch}
        res, send_patch = await self.send_order(merged)
        return res, {**prep_patch, **send_patch}

    async def cancel_order(self, state: dict[str, Any], order_id: str) -> tuple[ActionResult, dict[str, Any]]:
        task: ShoppingTask = state["task"]
        if not task.permissions.place_order:
            return ActionResult(status="REJECTED", code="PERMISSION_DENIED"), {}
        idem_key = f"cancel:{order_id}"
        try:
            resp = await self.client.cancel_order(order_id, idem_key)
        except PlatformError as exc:
            if exc.status in (404, 405, 501):
                return ActionResult(status="UNSUPPORTED", code=exc.code, data=exc.data), {}
            status = "TRANSIENT_ERROR" if exc.code == "NETWORK_ERROR" or exc.status >= 500 else "REJECTED"
            return ActionResult(status=status, code=exc.code, data=exc.data), {}
        order_patch = dict(state["order"]) if state.get("order") else {"orderId": order_id}
        order_patch["status"] = resp.get("status", "Cancelled")
        await self._log(task.task_id, "CANCEL_ORDER_OK", {"order_id": order_id})
        return ActionResult(status="SUCCESS", data=resp), {"order": order_patch, "status": TaskState.CANCELLED}
