"""Real ConsoleRuntime implementation bridging P1's Console API (B8) to P3's Agent Core (B4/B5/B6/B7/B3)."""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from cryptography.fernet import Fernet
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import select

from livedeal.config import Settings
from livedeal.console_api import ApiError, NOT_RUNNING, RequestDraft
from livedeal.db import Database, Grant, Task, TraceLogger
from livedeal.gateway import ATTRIBUTE_LABEL
from livedeal.graph import make_serde
from livedeal.llm import LlmGateway, LlmProtocol, make_chat_model, parse_request as llm_parse_request
from livedeal.models import ConfirmCard, SellerSpeech, ShoppingTask, TaskState, WorldModel
from livedeal.payment_demo import MoMoDemoPaymentProvider
from livedeal.platform_client import AgentApiClient
from livedeal.runtime import TERMINAL_STATES, Supervisor, TaskLimitError, open_postgres_checkpointer
from livedeal.stt import OpenAiSpeechToText, SpeechToText

log = logging.getLogger(__name__)

# A confirm turn includes sending the order, which has its own 15s HTTP timeout.
ACTION_SAVE_TIMEOUT_S = 30.0

_PERMISSION_PROMPT = {
    "ask_seller": "Cho phép Agent comment hỏi người bán thông số còn thiếu?",
    "place_order": "Cho phép Agent đặt đơn COD khi đạt đủ điều kiện?",
    "add_to_cart": "Cho phép Agent thêm sản phẩm vào giỏ live?",
    "claim_voucher": "Cho phép Agent lưu voucher công khai?",
}


def adapt_state_for_console(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Converts nested LangGraph AgentState into the flat snake_case view expected by Console API & UI."""
    if not raw:
        return None

    world: WorldModel = raw.get("world") or WorldModel()
    task: ShoppingTask | None = raw.get("task")
    status = str(raw.get("status", TaskState.WATCHING))
    evaluations: dict[str, dict[str, Any]] = raw.get("evaluations") or {}
    card: ConfirmCard | None = raw.get("card")
    order: dict[str, Any] | None = raw.get("order")
    user_question: dict[str, Any] | None = raw.get("user_question")

    # Pick focal candidate for display: active card -> pinned item -> first evaluated matching item
    focus_id: str | None = None
    if card is not None:
        focus_id = card.live_product_id
    elif world.pinned and world.pinned in world.cart:
        focus_id = world.pinned
    elif evaluations:
        focus_id = next(
            (lp_id for lp_id, ev in evaluations.items() if ev.get("category") == "PASS" and lp_id in world.cart),
            next(iter(evaluations.keys()), None),
        )

    candidate_name: str | None = None
    eval_view: dict[str, str] = {}
    if focus_id and focus_id in world.cart:
        candidate_name = world.cart[focus_id].name
    if focus_id and focus_id in evaluations:
        ev = evaluations[focus_id]
        if ev.get("category"):
            eval_view["Loại sản phẩm"] = str(ev["category"])
        for spec_key, verdict in (ev.get("specs") or {}).items():
            label = ATTRIBUTE_LABEL.get(spec_key, spec_key)
            eval_view[label] = str(verdict)
        if ev.get("stock"):
            eval_view["Còn hàng"] = str(ev["stock"])
        if ev.get("budget"):
            budget_label = (
                f"Trong ngân sách ≤ {task.hard.max_total_vnd:,}đ".replace(",", ".")
                if task is not None
                else "Trong ngân sách"
            )
            eval_view[budget_label] = str(ev["budget"])

    view: dict[str, Any] = {
        "status": status,
        "reasons": list(raw.get("reasons") or []),
    }
    if task is not None:
        from livedeal.buyer_context import task_facts
        view["buyer_facts"] = [f.model_dump(by_alias=True) for f in task_facts(task).values()]
    if candidate_name:
        view["candidate"] = candidate_name
    if eval_view:
        view["evaluation"] = eval_view

    if card is not None:
        card_item = world.cart.get(card.live_product_id)
        view["card"] = {
            "card_id": card.card_id,
            "live_product_id": card.live_product_id,
            "variant_id": card_item.variant_id if card_item else None,
            "name": card_item.name if card_item else (candidate_name or card.live_product_id),
            "total": card.total,
            "voucher_applied": card.offer.voucher_code,
            "expires_at": card.expires_at.isoformat(),
            "evidence": list(card.evidence),
        }

    if user_question is not None:
        perm = (user_question.get("data") or {}).get("permission")
        reason = user_question.get("reason_code", "")
        data = user_question.get("data") or {}
        if perm:
            text = _PERMISSION_PROMPT.get(perm, reason or "Cần bạn xác nhận")
        elif reason == "SELLER_NEEDS_CONTEXT":
            text = f"Shop hỏi: {data.get('quote', '')} Bạn muốn chia sẻ câu trả lời nào?"
        elif reason == "PICK_TARGET_PRODUCT":
            text = "Shop chưa ghim sản phẩm phù hợp. Bạn muốn săn đích danh mẫu nào trong giỏ live?"
        elif reason == "CONFIRM_APPROX_FACT":
            obs = data.get("observation") or {}
            quote = obs.get("quote", "")
            confirm_quote = data.get("confirm_quote") or obs.get("confirm_quote")
            item_name = data.get("item_name", "sản phẩm")
            if confirm_quote:
                text = (
                    f"Người bán nói về {item_name}: “{quote}” và xác nhận ngắn “{confirm_quote}” "
                    "(chưa nhắc lại con số chính xác). Bạn muốn chấp nhận hay để mình hỏi lại shop?"
                )
            else:
                text = f"Người bán nói về {item_name}: “{quote}” (ước lượng, chưa chốt chắc). Bạn muốn chấp nhận hay để mình hỏi lại shop?"
        elif reason == "OVER_BUDGET_OPTIONS":
            item_name = data.get("name", "sản phẩm")
            total = int(data.get("total") or 0)
            delta = int(data.get("delta") or 0)
            text = f"{item_name} đạt đủ thông số nhưng tổng {total:,}đ (vượt ngân sách {delta:,}đ). Bạn muốn chờ mã giảm giá hay nâng ngân sách?".replace(",", ".")
        elif reason == "OUT_OF_QUESTIONS_OPTIONS":
            item_name = data.get("name", "sản phẩm")
            text = f"Đã hỏi hết lượt cho {item_name} nhưng shop chưa trả lời đủ. Bạn muốn tiếp tục nghe hay dừng task?"
        else:
            text = reason or "Cần bạn xác nhận"
        view["question_for_user"] = {
            "question_id": user_question.get("question_id", ""),
            "reason_code": reason,
            "text": text,
            "permission": perm,
            "live_product_id": user_question.get("live_product_id"),
            "attribute": user_question.get("attribute"),
            "data": data,
        }

    if order is not None:
        view["order"] = {
            "order_id": order.get("orderId") or order.get("order_id"),
            "order_code": order.get("orderCode") or order.get("order_code") or "",
            "operation_id": order.get("operationId") or order.get("operation_id"),
            "total": order.get("total", 0),
            "status": order.get("status", "Pending"),
            "payment_method": order.get("paymentMethod") or order.get("payment_method") or "COD",
            "payment_status": order.get("paymentStatus") or order.get("payment_status") or "Pending",
            "payment_transaction_id": order.get("paymentTransactionId") or order.get("payment_transaction_id"),
        }

    pending_order = raw.get("pending_order")
    if isinstance(pending_order, dict):
        pay = pending_order.get("payment")
        view["pending_order"] = {
            "operation_id": pending_order.get("operation_id"),
            "card_id": pending_order.get("card_id"),
            "payment_method": pending_order.get("payment_method") or "COD",
            "expected_total": pending_order.get("expected_total"),
            "payment": dict(pay) if isinstance(pay, dict) else None,
            "created_at": pending_order.get("created_at"),
        }

    last_payment = raw.get("last_payment_outcome")
    if isinstance(last_payment, dict):
        view["last_payment_outcome"] = dict(last_payment)

    # Live watching & shop interaction activity summary (consumed by Chatbot Widget / SDK)
    questions = list(raw.get("questions") or [])
    recent_speech = [s for s in (raw.get("recent_speech") or []) if isinstance(s, str) and s.strip()]
    reply_timeout_s = task.limits.reply_timeout_s if task is not None else 45
    waiting_q = next((q for q in reversed(questions) if getattr(q, "status", None) == "waiting"), None)
    last_q = questions[-1] if questions else None
    pinned_item = world.cart.get(world.pinned) if world.pinned else None
    target_lp_id = task.product.target_live_product_id if task is not None else None
    target_item = world.cart.get(target_lp_id) if target_lp_id else None

    pending_q_view = None
    if waiting_q is not None:
        q_item = world.cart.get(waiting_q.live_product_id)
        asked_at = waiting_q.asked_at if waiting_q.asked_at.tzinfo else waiting_q.asked_at.replace(tzinfo=UTC)
        deadline_dt = waiting_q.deadline(reply_timeout_s) if hasattr(waiting_q, "deadline") else (asked_at + timedelta(seconds=reply_timeout_s))
        deadline_dt = deadline_dt if deadline_dt.tzinfo else deadline_dt.replace(tzinfo=UTC)
        pending_q_view = {
            "question_id": waiting_q.question_id,
            "text": waiting_q.text,
            "item_name": q_item.name if q_item else candidate_name,
            "attributes": list(waiting_q.attributes) if waiting_q.attributes else [waiting_q.attribute],
            "asked_at": asked_at.isoformat(),
            "timeout_at": deadline_dt.isoformat(),
        }

    last_q_view = None
    if last_q is not None:
        asked_at = last_q.asked_at if last_q.asked_at.tzinfo else last_q.asked_at.replace(tzinfo=UTC)
        last_q_view = {
            "question_id": last_q.question_id,
            "text": last_q.text,
            "status": last_q.status,
            "asked_at": asked_at.isoformat(),
        }

    view["live_activity"] = {
        "live_id": task.live_id if task is not None else None,
        "live_status": world.live_status,
        "pinned_name": pinned_item.name if pinned_item else None,
        "target_name": target_item.name if target_item else (task.product.query if task is not None else None),
        "questions_asked": len(questions),
        "max_questions": task.limits.max_questions if task is not None else 3,
        "pending_question": pending_q_view,
        "last_question": last_q_view,
        "last_seller_speech": recent_speech[-1] if recent_speech else None,
        "recent_speech": recent_speech[-3:],
    }

    return view


class LiveConsoleRuntime:
    """Connects FastAPI Console API (B8) with P3's Supervisor, LangGraph, LLM Gateway, and STT."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        llm: LlmProtocol | None = None,
        checkpointer: Any = None,
        platform_factory: Callable[[str], Any] | None = None,
        stt_factory: Callable[[], SpeechToText | None] | None = None,
        momo_provider: MoMoDemoPaymentProvider | None = None,
        momo_demo_enabled: bool = True,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.settings = settings
        self.db = db
        self._cipher = Fernet(settings.token_enc_key)
        self._trace = TraceLogger(db)
        self._now = now
        self._llm = llm
        self._injected_checkpointer = checkpointer
        self._platform_factory = platform_factory or (
            lambda token: AgentApiClient(settings.platform_base_url, settings.agent_client_id, token)
        )
        self._stt_factory = stt_factory
        self._momo_provider: MoMoDemoPaymentProvider | None = (
            momo_provider
            if momo_provider is not None
            else (MoMoDemoPaymentProvider(now=self._now, db=self.db, delegated_demo_paid=settings.delegated_momo_demo_paid) if momo_demo_enabled else None)
        )
        self._exit_stack = AsyncExitStack()
        self._supervisor: Supervisor | None = None
        self._clients: dict[str, Any] = {}

    def supported_payment_methods(self, grant_limits: dict[str, Any] | None) -> list[str]:
        """Returns payment methods BOTH permitted by the buyer's grant AND actually supported by the demo backend."""
        raw_allowed = (grant_limits or {}).get("allowedPaymentMethods")
        allowed = list(raw_allowed) if isinstance(raw_allowed, list) else ["COD"]
        methods: list[str] = []
        if "COD" in allowed:
            methods.append("COD")
        if "MoMo" in allowed and self._momo_provider is not None:
            methods.append("MoMo")
        return methods

    def _get_llm(self) -> LlmProtocol:
        if self._llm is None:
            if not self.settings.openai_api_key:
                raise ApiError(503, "LLM_NOT_CONFIGURED", "Thiếu OPENAI_API_KEY cho Agent")
            model = make_chat_model(self.settings.openai_api_key, self.settings.llm_model)
            self._llm = LlmGateway(model)
        return self._llm

    def _make_stt(self) -> SpeechToText | None:
        if self._stt_factory is not None:
            return self._stt_factory()
        if not self.settings.openai_api_key:
            return None
        return OpenAiSpeechToText(api_key=self.settings.openai_api_key, model=self.settings.stt_model)

    def _make_supervisor(self, checkpointer: Any) -> Supervisor:
        return Supervisor(
            checkpointer=checkpointer,
            llm=self._llm,
            trace=self._trace,
            speech_needs_confirm=self.settings.speech_needs_confirm,
            dialogue_mode=self.settings.dialogue_mode,
            segment_queue_max=self.settings.segment_queue_max,
            stt_timeout_s=self.settings.stt_timeout_s,
            llm_budget_capacity=self.settings.llm_budget_capacity,
            llm_budget_refill_per_min=self.settings.llm_budget_refill_per_min,
            llm_budget_reserve_p0=self.settings.llm_budget_reserve_p0,
            now=self._now,
        )

    def _ensure_supervisor(self) -> Supervisor:
        if self._supervisor is None:
            checkpointer = self._injected_checkpointer or MemorySaver(serde=make_serde())
            self._supervisor = self._make_supervisor(checkpointer)
        return self._supervisor

    async def startup(self) -> None:
        checkpointer = self._injected_checkpointer
        if checkpointer is None:
            # Fail loudly: a silent in-memory fallback loses every task and order in flight on restart.
            # On Windows run uvicorn with --loop asyncio:SelectorEventLoop (psycopg cannot use Proactor).
            checkpointer = await self._exit_stack.enter_async_context(
                open_postgres_checkpointer(self.settings.database_url)
            )

        self._supervisor = self._make_supervisor(checkpointer)
        await self._recover_running_tasks()

    async def _recover_running_tasks(self) -> None:
        sup = self._ensure_supervisor()
        try:
            async with self.db.session() as s:
                rows = (
                    await s.execute(
                        select(Task, Grant)
                        .join(Grant, Grant.id == Task.grant_id)
                        .where(Task.status.not_in(NOT_RUNNING))
                    )
                ).all()
        except Exception as exc:
            log.warning("Skipping task recovery on startup: %s", exc)
            return

        for task_row, grant in rows:
            try:
                state = await sup.get_state(task_row.task_id)
                if state is None:
                    continue
                shopping = ShoppingTask.model_validate(task_row.task)
                deadline = task_row.task.get("deadlineAt")
                if deadline and shopping.deadline_at is None:
                    shopping = shopping.model_copy(update={"deadline_at": datetime.fromisoformat(deadline)})
                token = self._cipher.decrypt(grant.token_enc.encode()).decode()
                client = self._platform_factory(token)
                self._clients[shopping.task_id] = client
                llm = self._llm if self._llm is not None else (
                    self._get_llm() if self.settings.openai_api_key else None
                )
                await sup.start(
                    shopping,
                    account_id=grant.account_id,
                    client=client,
                    llm=llm,
                    stt=self._make_stt(),
                    grant_scopes=set(grant.scopes),
                    allowed_payment_methods=set(self.supported_payment_methods(grant.limits)),
                    momo_provider=self._momo_provider,
                )
            except Exception as exc:
                log.warning("Could not recover task %s: %s", task_row.task_id, exc)

    async def shutdown(self) -> None:
        if self._supervisor is not None:
            await self._supervisor.stop_all()
        for client in list(self._clients.values()):
            close_fn = getattr(client, "aclose", None)
            if close_fn is not None:
                try:
                    await close_fn()
                except Exception:
                    pass
        self._clients.clear()
        await self._exit_stack.aclose()

    async def parse_request(
        self,
        text: str,
        max_total_vnd: int,
        *,
        available_categories: list[Any] | None = None,
    ) -> RequestDraft:
        draft = await llm_parse_request(
            self._get_llm(),
            text,
            max_total_vnd,
            available_categories=available_categories,
        )
        return RequestDraft(
            product_query=draft.product_query,
            category=draft.category,
            specs=draft.specs,
            buyer_facts=draft.buyer_facts, unresolved_requirements=draft.unresolved_requirements,
            soft=draft.soft,
            clarifications=draft.clarifications,
        )

    async def start(
        self,
        task: ShoppingTask,
        grant_id: str,
        deadline_at: datetime | None,
        *,
        no_listen: bool = False,
    ) -> None:
        async with self.db.session() as s:
            grant = await s.get(Grant, grant_id)
            owner = await s.get(Task, task.task_id)
            if owner and owner.grant_id != grant_id:
                raise ApiError(404, "TASK_NOT_FOUND")
        if grant is None:
            raise ApiError(401, "NOT_CONNECTED", "Không tìm thấy kết nối hợp lệ")

        token = self._cipher.decrypt(grant.token_enc.encode()).decode()
        client = self._platform_factory(token)
        if deadline_at is not None and task.deadline_at is None:
            task = task.model_copy(update={"deadline_at": deadline_at})

        llm = self._llm if self._llm is not None else (
            self._get_llm() if self.settings.openai_api_key else None
        )
        stt = None if no_listen else self._make_stt()
        sup = self._ensure_supervisor()
        try:
            await sup.start(
                task,
                account_id=grant.account_id,
                client=client,
                llm=llm,
                stt=stt,
                grant_scopes=set(grant.scopes),
                allowed_payment_methods=set(self.supported_payment_methods(grant.limits)),
                momo_provider=self._momo_provider,
            )
        except TaskLimitError as exc:
            close_fn = getattr(client, "aclose", None)
            if close_fn is not None:
                await close_fn()
            code = "SYSTEM_BUSY" if exc.code == "SYSTEM_LIMIT_EXCEEDED" else exc.code
            raise ApiError(409, code, str(exc)) from exc
        self._clients[task.task_id] = client

    async def submit_user_action(self, task_id: str, payload: dict[str, Any]) -> None:
        sup = self._ensure_supervisor()
        try:
            saved = await sup.submit_user_action(task_id, payload)
        except KeyError as exc:
            raise ApiError(409, "NOT_RUNNING", "Task không còn chạy") from exc
        # Answer only once it is in the checkpoint, so a restart cannot lose a Stop the buyer was told about.
        try:
            kept = await asyncio.wait_for(asyncio.shield(saved), ACTION_SAVE_TIMEOUT_S)
        except TimeoutError as exc:
            # Still queued: it will be applied, so this must not read as "nothing happened".
            raise ApiError(504, "ACTION_PENDING",
                           "Hệ thống đang bận, thao tác vẫn có thể được thực hiện. Xem lại trạng thái trước khi bấm lại"
                           ) from exc
        if not kept:
            raise ApiError(503, "ACTION_NOT_SAVED", "Chưa xác nhận được thao tác, hãy xem lại trạng thái rồi thử lại")

    async def complete_momo_demo_payment(
        self,
        task_id: str,
        operation_id: str,
        outcome: Literal["paid", "failed", "expired", "cancelled"],
    ) -> dict[str, Any]:
        """Completes an in-flight MoMo (demo) transaction and advances the task state idempotently."""
        if self._momo_provider is None:
            raise ApiError(400, "PAYMENT_NOT_ALLOWED", "Ví MoMo chưa được hỗ trợ trên backend này")
        cur = await self.get_state(task_id)
        if cur is None:
            raise ApiError(409, "NOT_RUNNING", "Task không còn chạy")
        existing_order = cur.get("order")
        if existing_order and existing_order.get("operation_id") == operation_id:
            pay = await self._momo_provider.get_status(operation_id)
            return {"payment": pay, "state": cur}
        pending = cur.get("pending_order")
        if not pending or pending.get("operation_id") != operation_id or pending.get("payment_method") != "MoMo":
            raise ApiError(
                409,
                "PAYMENT_NOT_PENDING",
                "Không có giao dịch Ví MoMo đang chờ khớp với mã thao tác này",
            )
        if await self._momo_provider.get_status(operation_id) is None:
            raise ApiError(409, "PAYMENT_RESULT_UNKNOWN")
        await self.submit_user_action(task_id, {
            "type": "USER_PAYMENT_RESULT", "operation_id": operation_id, "demo_outcome": outcome})
        pay = await self._momo_provider.get_status(operation_id)
        updated = await self.get_state(task_id)
        if not pay or (outcome == "paid" and pay.get("status") == "PENDING"):
            raise ApiError(409, "PAYMENT_NOT_AUTHORIZED")
        return {"payment": pay, "state": updated}

    async def submit_speech(
        self,
        task_id: str,
        text: str,
        *,
        product_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        sup = self._ensure_supervisor()
        ts = occurred_at or self._now()
        speech = SellerSpeech(
            speech_id=f"s_{uuid.uuid4().hex[:8]}",
            text=text,
            started_at=ts,
            ended_at=ts,
            pinned_live_product_id=product_id,
        )
        try:
            await sup.submit_speech(task_id, speech)
        except KeyError as exc:
            raise ApiError(409, "NOT_RUNNING", "Task không còn chạy") from exc

    async def get_state(self, task_id: str) -> dict[str, Any] | None:
        sup = self._ensure_supervisor()
        raw = await sup.get_state(task_id)
        running = task_id in sup._workers
        telemetry_fn = getattr(sup, "get_telemetry", None)
        telemetry = telemetry_fn(task_id) if callable(telemetry_fn) else None
        # Right after Start the worker has no checkpoint yet; None would make the Console call the task lost.
        if raw is None:
            if not running:
                return None
            base: dict[str, Any] = {"status": str(TaskState.WATCHING), "reasons": []}
            if telemetry:
                base["live_activity"] = {
                    "watching": telemetry.get("watching", True),
                    "sse_connected": telemetry.get("sse_connected", False),
                    "audio_status": telemetry.get("audio_status", "connecting"),
                    "last_seller_speech": telemetry.get("last_speech_text"),
                }
            return base
        view = adapt_state_for_console(raw)
        if telemetry and isinstance(view.get("live_activity"), dict):
            view["live_activity"].update({
                "watching": telemetry.get("watching", running),
                "sse_connected": telemetry.get("sse_connected", False),
                "audio_status": telemetry.get("audio_status", "disabled"),
            })
            if not view["live_activity"].get("last_seller_speech") and telemetry.get("last_speech_text"):
                view["live_activity"]["last_seller_speech"] = telemetry["last_speech_text"]
        # A crashed worker leaves a running-looking checkpoint. An order in flight stays visible as it is.
        if not running and view["status"] not in TERMINAL_STATES and raw.get("pending_order") is None:
            view["status"] = str(TaskState.ENDED)
            view["reasons"] = ["WORKER_LOST"]
        return view
