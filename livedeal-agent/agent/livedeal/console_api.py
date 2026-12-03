"""Agent Console API (spec 8.9). The signed-in user is the platform grant held in an encrypted cookie."""
import asyncio
import inspect
import json
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from typing import Annotated
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select

from livedeal.config import Settings
from livedeal.db import Database, Grant, Task, Trace, TraceLogger, account_task
from livedeal.gateway import ATTRIBUTE_LABEL
from livedeal.buyer_context import authorize_context, buyer_statement, task_facts
from livedeal.models import BuyerFact, Limits, PaymentDelegation, HardConstraints, Permissions, ProductQuery, ShoppingTask, SpecConstraint
from livedeal.platform_client import AgentApiClient, PlatformError

STATIC = Path(__file__).parent / "static"
SESSION_SECONDS = 7 * 24 * 3600
MAX_RUNNING_TASKS = 10  # whole system (spec 11)
NOT_RUNNING = {"DRAFT", "ORDERED", "CANCELLED", "ENDED"}
FINISHED = {"ORDERED", "CANCELLED", "ENDED"}
NON_CANCELLABLE_ORDER_STATUSES = frozenset({
    "Cancelled", "Shipped", "OnDelivere", "Delivered", "Completed", "Returning", "Refunded",
})
SCOPE_FOR = {"ask_seller": "live.comment", "add_to_cart": "cart.write", "place_order": "order", "claim_voucher": "voucher.claim"}
STATE_KEYS = (
    "status",
    "evaluation",
    "candidate",
    "card",
    "question_for_user",
    "order",
    "pending_order",
    "last_payment_outcome",
    "reasons",
)


# ---- what the buyer reads (spec 8.9) ---------------------------------------
# The runtime records codes; the sentences live here so they can be tested.

SPEC_NAME = {"capacity_liter": ("Dung tích", " L"), "warranty_months": ("Bảo hành", " tháng"),
             "power_w": ("Công suất", " W"), "color": ("Màu", ""), "size": ("Size", ""),
             "storage_gb": ("Bộ nhớ", " GB"), "weight_kg": ("Khối lượng", " kg")}
OPERATOR = {">=": "≥ ", "<=": "≤ ", ">": "> ", "<": "< ", "==": "", "in": "thuộc "}
REFUSED = {"PRICE_CHANGED": "giá hoặc sản phẩm vừa đổi", "OUT_OF_STOCK": "hết hàng", "LIVE_ENDED": "live đã kết thúc",
           "VOUCHER_INVALID": "mã giảm giá không dùng được", "VOUCHER_EXHAUSTED": "mã giảm giá đã hết lượt",
           "NO_DEFAULT_ADDRESS": "tài khoản chưa có địa chỉ mặc định, hãy thêm trên nền tảng",
           "LIMIT_EXCEEDED": "vượt giới hạn của kết nối", "PAYMENT_NOT_ALLOWED": "kết nối không cho phép cách thanh toán này",
           "SCOPE_MISSING": "kết nối không có quyền đặt đơn",
           "GRANT_REVOKED": "kết nối đã hết hiệu lực, hãy kết nối lại", "GRANT_EXPIRED": "kết nối đã hết hiệu lực, hãy kết nối lại"}
LOST = "Không còn dữ liệu của task này: Agent không đọc được live hoặc đã khởi động lại. Cần thì tạo task mới"
NOTES = {
    "OUT_OF_QUESTIONS": "Đã hỏi hết lượt, vẫn đang nghe người bán",
    "CONFIRM_TIMEOUT": "Thẻ xác nhận đã hết hạn",
    "CARD_EXPIRED": "Thẻ xác nhận đã hết hạn",
    "CARD_INVALIDATED": "Đề xuất trước không còn đúng",
    "CONFIRM_TOTAL_CHANGED": "Tổng tiền đã đổi, chờ đề xuất mới",
    "CONSTRAINT_NO_LONGER_MET": "Sản phẩm không còn đạt điều kiện",
    "ITEM_REMOVED": "Sản phẩm đã bị gỡ khỏi live",
    "USER_REJECTED": "Bạn đã từ chối đề xuất",
    "USER_STOPPED": "Bạn đã dừng task",
    "TASK_DEADLINE": "Đã hết thời gian theo dõi",
    "ORDER_RESULT_UNKNOWN": "Chưa rõ đơn đã đặt được chưa, hãy kiểm tra đơn trên nền tảng",
    "GRANT_REVOKED": "Kết nối đã bị thu hồi",
    "TASK_OR_LIVE_STOPPED": "Task hoặc live đã dừng",
    "PERMISSION_DENIED": "Task không có quyền đặt đơn",
    "CARD_NOT_FOUND": "Thẻ xác nhận không còn nữa",
    "CARD_INVALIDATED_SPEECH_GAP": "Mất đoạn âm thanh, cần xác minh lại lời người bán trước khi đặt đơn",
    "PAYMENT_NOT_ALLOWED": "Kết nối hiện tại không hỗ trợ phương thức thanh toán này",
    "MOMO_PENDING": "Đang chờ xác nhận thanh toán Ví MoMo",
    "MOMO_PAID": "Thanh toán Ví MoMo thành công",
    "MOMO_FAILED": "Thanh toán Ví MoMo thất bại, chưa tạo đơn",
    "MOMO_EXPIRED": "Giao dịch Ví MoMo đã hết hạn, chưa tạo đơn",
    "MOMO_CANCELLED": "Bạn đã huỷ thanh toán Ví MoMo, chưa tạo đơn",
    "WORKER_LOST": "Task dừng do lỗi. Hãy tạo task mới",
}
# Why a pressed "Xác nhận" did not place the order (graph.perceive writes these as the reason code).
CONFIRM_FAILURES = {"CONFIRM_TOTAL_CHANGED", "CARD_EXPIRED", "ITEM_REMOVED", "CONSTRAINT_NO_LONGER_MET",
                    "TASK_OR_LIVE_STOPPED", "PERMISSION_DENIED", "CARD_NOT_FOUND", "PAYMENT_NOT_ALLOWED"}
SENTENCES = {
    ("perceive", "SNAPSHOT_APPLIED"): "Đã vào live, đang theo dõi",
    ("perceive", "LIVE_STARTED"): "Live đã bắt đầu",
    ("perceive", "LIVE_ENDED"): "Live đã kết thúc",
    ("perceive", "LIVE_PRODUCT_ADDED"): "Shop thêm sản phẩm vào live",
    ("perceive", "LIVE_PRODUCT_CHANGED"): "Shop vừa đổi sản phẩm trong live (ghim, giá hoặc tồn)",
    ("perceive", "LIVE_PRODUCT_REMOVED"): "Shop gỡ một sản phẩm khỏi live",
    ("perceive", "LIVE_VOUCHER_STARTED"): "Shop vừa tung mã giảm giá",
    ("perceive", "LIVE_VOUCHER_ENDED"): "Một mã giảm giá đã tắt",
    ("perceive", "ORDER_STATUS_CHANGED"): "Trạng thái đơn đã đổi",
    ("perceive", "GRANT_REVOKED"): NOTES["GRANT_REVOKED"],
    ("perceive", "SPEECH_SWITCHED_PIN"): "Shop đã chuyển món, sẽ hỏi lại kèm tên sản phẩm",
    ("perceive", "SPEECH_LLM_SKIPPED"): "Đã hết lượt phân tích lời người bán",
    ("perceive", "TIMER_QUESTION_TIMEOUT"): "Shop chưa trả lời câu hỏi",
    ("perceive", "CONFIRM_VERIFIED"): "Bạn đã xác nhận, giá và điều kiện vẫn đúng",
    ("perceive", "USER_REJECTED"): NOTES["USER_REJECTED"],
    ("perceive", "USER_STOPPED"): NOTES["USER_STOPPED"],
    ("act", "ASK_USER"): "Cần bạn trả lời trên màn hình",
    ("perceive", "PERMISSION_DECLINED"): "Bạn đã từ chối cấp quyền, Agent sẽ không hỏi lại",
    ("runtime", "TURN_ERROR"): "Gặp lỗi khi xử lý một sự kiện, vẫn tiếp tục theo dõi",
    ("act", "OUT_OF_QUESTIONS"): NOTES["OUT_OF_QUESTIONS"],
    ("act", "OVER_BUDGET_WAITING"): "Đủ thông số nhưng vượt giá tối đa, chờ giảm giá hoặc mã",
    ("act", "STOPPED"): "Task đã dừng",
    ("act", "LIVE_ENDED"): "Live đã kết thúc, task dừng",
    ("send_order", "ORDER_SUCCESS"): "Đã đặt đơn thành công",
    ("send_order", "ORDER_PENDING"): "Đang chờ xác nhận thanh toán Ví MoMo",
    ("send_order", "ORDER_TRANSIENT_ERROR"): "Chưa đặt được đơn do lỗi tạm thời, sẽ kiểm tra rồi thử lại",
    ("gateway", "MOMO_PAYMENT_PENDING"): "Đang chờ xác nhận thanh toán Ví MoMo",
    ("gateway", "MOMO_PAYMENT_PAID"): "Thanh toán Ví MoMo thành công, đang gửi yêu cầu tạo đơn",
    ("gateway", "MOMO_PAYMENT_FAILED"): "Thanh toán Ví MoMo thất bại, chưa tạo đơn",
    ("gateway", "MOMO_PAYMENT_EXPIRED"): "Giao dịch Ví MoMo đã hết hạn, chưa tạo đơn",
    ("gateway", "MOMO_PAYMENT_CANCELLED"): "Bạn đã huỷ thanh toán Ví MoMo, chưa tạo đơn",
    ("reconcile_order", "ORDER_RECONCILED_FOUND"): "Đã tìm thấy đơn trên nền tảng",
    ("reconcile_order", "ORDER_RESULT_UNKNOWN"): NOTES["ORDER_RESULT_UNKNOWN"],
    ("reconcile_order", "RECONCILE_ERROR"): "Chưa kiểm tra được đơn, sẽ thử lại",
    ("reconcile_order", "RECONCILE_RESEND"): "Chưa thấy đơn, gửi lại đúng yêu cầu cũ",
    ("reconcile_order", "RECONCILE_ONLY_STOPPED"): "Task đã dừng, chỉ kiểm tra xem đơn có được tạo không",
    ("listener", "LISTENER_STOPPED_AUTH"): "Không còn quyền nghe live",
    ("act", "USER_REJECTED_STOP"): "Bạn đã từ chối và dừng task",
    ("send_order", "ORDER_UNSUPPORTED"): "Nền tảng chưa hỗ trợ đặt đơn này",
    ("listener", "STT_ERROR"): "Không chuyển được giọng nói thành chữ",
    ("listener", "LISTENER_CONNECTED"): "Đã kết nối âm thanh live, đang nghe người bán nói",
    ("listener", "LISTENER_DISCONNECTED"): "Mất kết nối âm thanh, đang nối lại",
    ("listener", "MEDIA_TOKEN_ERROR"): "Chưa vào được kênh âm thanh của live",
    ("listener", "LISTEN_CAP_REACHED"): "Đã nghe đủ thời gian tối đa",
}
# The decision codes of policy.decide(): each one shows up again as an action.
DECISIONS = {"ORDERING_IN_PROGRESS", "ALREADY_ORDERED", "LIVE_ENDED", "STOPPED", "USER_CONFIRMED", "ASKING_USER",
             "AWAITING_CONFIRMATION", "AUTO_ORDER_MATCH", "NEED_PERMISSION_PLACE_ORDER", "CONFIRM_FIRST_MATCH",
             "WAITING_REPLY", "NEED_PERMISSION_ASK_SELLER", "OUT_OF_QUESTIONS", "OUT_OF_QUESTIONS_WAITING",
             "QUESTION_COOLDOWN", "MISSING_HARD_SPEC", "OVER_BUDGET_WAITING", "WATCHING", "DUPLICATE_EVENT",
             "DECLINED_ASK_SELLER", "DECLINED_PLACE_ORDER"}
# Internal steps and repeats of a row that already has a sentence, matched by the start of the code.
HIDDEN = {
    "act": ("ASK_SELLER_", "WATCHING", "WAITING_REPLY", "ASKING_USER", "AWAITING_CONFIRMATION", "QUESTION_COOLDOWN",
            "OUT_OF_QUESTIONS_WAITING", "ORDERING_IN_PROGRESS", "ALREADY_ORDERED", "DECLINED_"),
    "gateway": ("ADD_TO_CART_OK", "REMOVE_FROM_CART", "PLACE_ORDER_"),
    "perceive": ("DUPLICATE_EVENT", "SPEECH_NO_FACTS", "SPEECH_UNRESOLVED", "TIMER_", "USER_", "STALE_ANSWER"),
    "listener": ("STT_EMPTY",),
}


def money(value: int) -> str:
    return f"{value:,}".replace(",", ".") + "đ"


def condition_label(spec: dict) -> str:
    name, unit = SPEC_NAME.get(spec["key"], (spec["key"], ""))
    value = spec["value"]
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    return f"{name} {OPERATOR.get(spec['op'], '')}{value}{unit}"


def evidence_line(item: str) -> str:
    """`seller_speech:key=value (quote)` or `catalog:key=value`, as the graph writes them."""
    source, _, rest = item.partition(":")
    if source == "buyer_check":
        return f"Bạn cần tự kiểm: {rest}"
    if source == "seller_speech" and "(" in rest:
        return f"Người bán nói: “{rest.split('(', 1)[1].removesuffix(')')}”"
    if source == "catalog" and "=" in rest:
        key, value = rest.split("=", 1)
        name, unit = SPEC_NAME.get(key, (key, ""))
        return f"Thông tin sản phẩm: {name} {value}{unit}"
    return item


def note(reason: str) -> str | None:
    code, _, detail = reason.partition(":")
    if code == "QUOTE_ERROR":
        return "Không lấy được giá mới từ nền tảng"
    if code == "RECHECK_ERROR":
        return "Chưa đọc lại được sản phẩm, hãy xác nhận lại"
    if code == "ORDER_REJECTED":
        return f"Nền tảng từ chối đơn: {REFUSED.get(detail, 'điều kiện đặt đơn không còn đúng')}"
    return NOTES.get(reason)


def describe(node: str, reason_code: str, evidence: list[str], data: dict) -> str | None:
    """The timeline sentence for one trace row; None keeps an internal step off the screen."""
    if (node, reason_code) == ("perceive", "SPEECH_GAP"):
        return {
            "STT_FAILED": "Chưa nhận diện được lời người bán trong đoạn vừa nghe",
            "STT_TIMEOUT": "Chuyển giọng nói thành chữ quá thời gian chờ",
            "OVERFLOW": "Một đoạn lời nói chưa được xử lý kịp",
            "RESTART": "Đã bật lại bộ nghe sau khi khôi phục nhiệm vụ",
            "DISCONNECTED": "Đã nối lại âm thanh sau khi mất kết nối",
        }.get(data.get("gap_reason"), "Một đoạn lời nói cần được xác minh lại")
    if (node, reason_code) == ("gateway", "ASK_SELLER_SENT") and data.get("text"):
        return f"Đã hỏi shop: “{data['text']}”"
    if node == "gateway" and reason_code.startswith("ASK_SELLER_"):
        return "Chưa gửi được câu hỏi cho shop"
    if node == "gateway" and reason_code.startswith("ADD_TO_CART_") and reason_code != "ADD_TO_CART_OK":
        return "Chưa thêm được vào giỏ, vẫn đặt đơn được"
    if (node, reason_code) == ("perceive", "SPEECH_FACTS_EXTRACTED") and evidence:
        return f"Người bán: “{evidence[0].split(':', 1)[-1]}”"
    if (node, reason_code) == ("perceive", "SPEECH_APPROX_OBSERVED") and evidence:
        return f"Người bán nói ước lượng: “{evidence[0].split(':', 1)[-1]}”"
    if (node, reason_code) == ("act", "PROPOSE_CARD") and data.get("total") is not None:
        voucher = f", đã áp mã {data['voucher']}" if data.get("voucher") else ""
        return f"Đạt điều kiện: tổng {money(data['total'])}{voucher}. Chờ bạn xác nhận"
    if (node, reason_code) == ("send_order", "ORDER_REJECTED"):
        return note(f"ORDER_REJECTED:{data.get('code') or ''}")
    if (node, reason_code) == ("prepare_order", "TASK_DEADLINE"):
        return "Chưa đặt đơn: đã quá hạn của task"
    if node in ("perceive", "prepare_order") and (
            reason_code in CONFIRM_FAILURES or reason_code.startswith(("QUOTE_ERROR:", "RECHECK_ERROR:"))):
        return f"Chưa đặt đơn: {note(reason_code)}"
    # `act` repeats the reason of a recheck that `prepare_order` already explained.
    if (node, reason_code) == ("act", "TASK_DEADLINE"):
        return None
    if node == "act" and (reason_code in CONFIRM_FAILURES or reason_code.startswith("RECHECK_ERROR:")):
        return None
    if sentence := SENTENCES.get((node, reason_code)):
        return sentence
    # Any other reconcile code is the platform refusing the lookup, so nobody knows if the order exists.
    if node == "reconcile_order":
        return NOTES["ORDER_RESULT_UNKNOWN"]
    if (node in ("evaluate", "prepare_order") or (node == "decide" and reason_code in DECISIONS)
            or reason_code.startswith(HIDDEN.get(node, ()))):
        return None
    # A code this table does not know is shown as it is rather than silently lost.
    return " · ".join(evidence) or reason_code


def present(task: dict, state: dict) -> dict:
    """Swaps the runtime's codes in a state view for what the page shows."""
    specs = task.get("hard", {}).get("specs", [])
    labels = {ATTRIBUTE_LABEL.get(spec["key"], spec["key"]): condition_label(spec) for spec in specs}
    shown = dict(state)
    if "evaluation" in shown:
        shown["evaluation"] = {labels.get(key, key): verdict for key, verdict in shown["evaluation"].items()}
    if shown.get("card") and shown["card"].get("evidence"):
        shown["card"] = shown["card"] | {"evidence": [evidence_line(item) for item in shown["card"]["evidence"]]}
    shown["spec_labels"] = [condition_label(spec) for spec in specs]
    shown["notes"] = list(dict.fromkeys(text for text in map(note, shown.pop("reasons", [])) if text))
    return shown


class AccountSelection(BaseModel):
    account_id: str = Field(alias="accountId")


class RequestDraft(BaseModel):
    """What the model may extract from the free text (B4); everything else comes from the form."""
    buyer_facts: list[BuyerFact] = Field(default_factory=list)
    unresolved_requirements: list[str] = Field(default_factory=list)
    product_query: str
    category: str
    specs: list[SpecConstraint] = []
    soft: list[SpecConstraint] = []
    clarifications: list[str] = []


class ConsoleRuntime(Protocol):
    """The seam to the agent runtime (B4, B7).

    `get_state` returns None for a task the runtime does not know, else a dict the page can draw:
      status            TaskState value
      candidate         product name, optional
      evaluation        {condition label: "PASS" | "UNKNOWN" | "FAIL"}
      card              {card_id, total, name}, only while waiting for confirmation
      question_for_user {question_id, text, permission}, only while ASKING_USER
      order             {order_code, total}
    Field names are snake_case. B7's internal state is nested differently: adapt it here, do not pass it through.
    """

    async def parse_request(self, text: str, max_total_vnd: int) -> RequestDraft: ...
    async def start(self, task: ShoppingTask, grant_id: str, deadline_at: datetime | None) -> None: ...
    async def submit_user_action(self, task_id: str, payload: dict) -> None: ...
    async def get_state(self, task_id: str) -> dict | None: ...


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message or code


class DraftBody(BaseModel):
    max_mission_questions: int = Field(default=6, ge=0, le=32)
    payment_delegation: PaymentDelegation | None = None
    public_statements: list[Annotated[str, Field(min_length=1, max_length=150, pattern=r"\S")]] = Field(default_factory=list, max_length=8)
    shared_household_size: int | None = Field(default=None, ge=1, le=99, strict=True)
    text: str = Field(min_length=1, max_length=500)
    live_url: str = Field(max_length=500)
    shop_url: str | None = Field(default=None, max_length=500)
    quantity: int = Field(default=1, ge=1, le=99)
    max_total_vnd: int = Field(gt=0)
    close_mode: Literal["auto_order", "confirm_first"]
    permissions: Permissions
    deadline_at: AwareDatetime | None = None
    scenario_options: dict[str, bool] | None = None


class CardBody(BaseModel):
    card_id: str
    payment_method: Literal["COD", "MoMo"] = Field(default="COD", alias="paymentMethod")

    model_config = {"populate_by_name": True}


class DisclosureChange(BaseModel):
    public_text: str | None = Field(default=None, min_length=1, max_length=150, pattern=r"\S")


class AnswerBody(BaseModel):
    public_reply: str | None = Field(default=None, min_length=1, max_length=150, pattern=r"\S")
    question_id: str
    answer: str = Field(max_length=500)
    grant_permission: str | None = None


class SpeechBody(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    product_id: str | None = Field(default=None, alias="productId")
    occurred_at: datetime | None = Field(default=None, alias="occurredAt")

    model_config = {"populate_by_name": True}


class CancelBody(BaseModel):
    reason: str = Field(default="Người dùng huỷ trên Mo:Live", max_length=300)


def create_app(settings: Settings, db: Database, runtime: ConsoleRuntime, *, exchange=None, platform=None,
               web_url: str | None = None) -> FastAPI:
    """`web_url` is where the platform's /connect-agent page lives; it equals the API host once deployed."""
    platform = platform or (lambda token: AgentApiClient(settings.platform_base_url, settings.agent_client_id, token))
    web_url = (web_url or settings.platform_base_url).rstrip("/")
    cipher = Fernet(settings.token_enc_key)
    trace = TraceLogger(db)
    # shortcut: one Console process; the one-task-per-account check needs a database lock to run several.
    if hasattr(db, "session") and not hasattr(db, "start_lock"):
        db.start_lock = asyncio.Lock()
    # shortcut: kept in memory like start_lock; a restart forgets the counts.
    recent_drafts: dict[str, list[float]] = {}
    drafting: set[str] = set()  # accounts with an analysis running: one each

    @asynccontextmanager
    async def lifespan(_):
        await db.init()
        startup_fn = getattr(runtime, "startup", None)
        if startup_fn is not None:
            await startup_fn()
        try:
            yield
        finally:
            shutdown_fn = getattr(runtime, "shutdown", None)
            if shutdown_fn is not None:
                await shutdown_fn()
            await db.close()

    app = FastAPI(title="Mo:Live", lifespan=lifespan, docs_url=None, redoc_url=None)

    origins = [o.strip().rstrip("/") for o in settings.allowed_embed_origins.split(",") if o.strip()]
    if web_url.startswith(("http://", "https://")) and web_url not in origins:
        origins.append(web_url)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(ApiError)
    async def api_error(_, error: ApiError):
        return JSONResponse({"code": error.code, "message": error.message}, status_code=error.status)

    @app.exception_handler(PlatformError)
    async def platform_error(_, error: PlatformError):
        status = error.status if error.status in (400, 401, 403, 404, 409, 429) else 502
        message = {"ORDER_NOT_CANCELLABLE": "Đơn đã giao cho vận chuyển, không huỷ được"}.get(error.code, "Nền tảng trả lỗi")
        return JSONResponse({"code": error.code, "message": message}, status_code=status)

    @app.middleware("http")
    async def json_only(request: Request, call_next):
        # A cross-site page can post a form with our cookie, but not application/json or Authorization: Bearer.
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            has_bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
            is_json = request.headers.get("content-type", "").startswith("application/json")
            if not is_json and not (has_bearer and request.method == "DELETE"):
                return JSONResponse({"code": "JSON_REQUIRED", "message": "Chỉ nhận JSON"}, status_code=415)
        return await call_next(request)

    # ---- session -------------------------------------------------------

    def session_key(grant: Grant) -> str:
        return f"{grant.id}:{grant.session_version or 0}"

    async def grant_from_key(key: str) -> Grant:
        # Sessions issued before versioning contain only the grant ID (version zero).
        grant_id, _, version = key.partition(":")
        async with db.session() as s:
            grant = await s.get(Grant, grant_id)
        if grant is None or (version or "0") != str(grant.session_version or 0):
            raise ApiError(401, "NOT_CONNECTED", "Phiên kết nối đã hết hạn")
        expires_at = grant.expires_at if grant.expires_at.tzinfo else grant.expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            raise ApiError(401, "NOT_CONNECTED", "Phiên kết nối đã hết hạn")
        return grant

    async def local_grant(request: Request) -> Grant:
        auth = request.headers.get("authorization", "")
        raw = request.cookies.get("session", "")
        if auth.lower().startswith("bearer "):
            raw = auth[7:].strip()
        elif request.url.path.endswith("/stream"):
            raw = request.query_params.get("token") or raw
        try:
            key = cipher.decrypt(raw.encode(), ttl=SESSION_SECONDS).decode()
        except InvalidToken:
            raise ApiError(401, "NOT_CONNECTED", "Chưa kết nối với nền tảng") from None
        grant = await grant_from_key(key)
        expected_account = request.headers.get("x-livehunt-account")
        if expected_account and expected_account != grant.account_id:
            raise ApiError(409, "ACCOUNT_CHANGED", "Tài khoản đã thay đổi. Hãy tải lại trang.")
        return grant

    def client_for(grant: Grant):
        return platform(cipher.decrypt(grant.token_enc.encode()).decode())

    async def current_grant(request: Request) -> Grant:
        grant = await local_grant(request)
        # Each request verifies platform revocation; an open SSE connection rechecks periodically.
        if time.monotonic() >= getattr(request.state, "next_grant_check", 0):
            client = client_for(grant)
            try:
                verify = getattr(client, "get_me", None)
                if verify is not None:
                    await verify()
            except PlatformError as error:
                if error.status == 401:
                    raise ApiError(401, "NOT_CONNECTED", "Quyền kết nối với nền tảng đã hết hiệu lực") from None
                raise
            finally:
                await client.aclose()
            request.state.next_grant_check = time.monotonic() + 10
        return grant

    def cookie(response, name: str, value: str, max_age: int):
        response.set_cookie(name, value, max_age=max_age, httponly=True, secure=True, samesite="lax")

    def saved_accounts(request: Request) -> dict[str, str]:
        raw = request.cookies.get("buyer_sessions", "")
        try:
            data = cipher.decrypt(raw.encode(), ttl=SESSION_SECONDS)
            if not data.startswith(b"buyer-sessions:"):
                return {}
            return json.loads(data.removeprefix(b"buyer-sessions:"))
        except InvalidToken:
            return {}

    def remember(response, accounts, grant, token):
        accounts.pop(grant.account_id, None)
        accounts[grant.account_id] = token
        # Keep the encrypted HttpOnly cookie below the browser's per-cookie size limit.
        recent = dict(list(accounts.items())[-5:])
        value = cipher.encrypt(b"buyer-sessions:" + json.dumps(recent).encode()).decode()
        cookie(response, "buyer_sessions", value, SESSION_SECONDS)

    @app.get("/api/v1/auth/accounts")
    async def list_accounts(request: Request):
        active = await current_grant(request)
        accounts = saved_accounts(request)
        other_ids = [key for key in reversed(accounts) if key != active.account_id] if active.account_id in accounts else []
        return JSONResponse({"accounts": other_ids},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/auth/accounts")
    async def add_account(request: Request):
        active = await current_grant(request)
        # Only a first-party browser session can opt into remembering its current buyer.
        token = request.cookies.get("session", "")
        try:
            key = cipher.decrypt(token.encode(), ttl=SESSION_SECONDS).decode()
        except InvalidToken:
            key = ""
        if key != session_key(active) and not (key == active.id and not active.session_version):
            raise ApiError(401, "NOT_CONNECTED", "Hãy mở Mo:Live trong trình duyệt để thêm tài khoản")
        response = JSONResponse({"connectUrl": "/api/connect/start?mode=add-account"})
        accounts = saved_accounts(request)
        remember(response, accounts if active.account_id in accounts else {}, active, token)
        return response

    @app.post("/api/v1/auth/switch")
    async def switch_account(body: AccountSelection, request: Request):
        active = await current_grant(request)
        accounts = saved_accounts(request)
        token = accounts.get(body.account_id, "")
        try:
            key = cipher.decrypt(token.encode(), ttl=SESSION_SECONDS).decode()
        except InvalidToken:
            raise ApiError(401, "NOT_CONNECTED", "Hãy đăng nhập lại tài khoản này") from None
        target = await grant_from_key(key)
        if target.account_id != body.account_id or active.account_id not in accounts:
            raise ApiError(401, "NOT_CONNECTED", "Hãy đăng nhập lại tài khoản này")
        client = client_for(target)
        try:
            verify = getattr(client, "get_me", None)
            if verify is not None:
                await verify()
        finally:
            await client.aclose()
        response = JSONResponse({"accountId": target.account_id})
        cookie(response, "session", token, SESSION_SECONDS)
        return response

    @app.post("/api/v1/auth/logout")
    async def logout(request: Request):
        async with db.start_lock:
            try:
                grant = await local_grant(request)
            except ApiError as error:
                if error.status != 401:
                    raise
                pass  # Idempotent logout also clears the cookie after expiry.
            else:
                async with db.session.begin() as s:
                    stored = await s.get(Grant, grant.id)
                    stored.session_version = (stored.session_version or 0) + 1
        response = JSONResponse({"connected": False})
        for name in ("session", "connect_state", "connect_mode", "buyer_sessions"):
            response.delete_cookie(name, secure=True, httponly=True, samesite="lax")
        return response

    async def ensure_idle(account_id: str):
        async with db.session() as s:
            rows = (await s.scalars(select(Task).join(Grant, Grant.id == Task.grant_id)
                                    .where(Grant.account_id == account_id, Task.status.not_in(NOT_RUNNING)))).all()
        for row in rows:
            if (await status_of(row))[0] not in NOT_RUNNING:
                raise ApiError(409, "TASK_RUNNING", "Hãy dừng nhiệm vụ đang chạy trước khi đổi quyền")

    def reauth_key(ticket: str) -> str:
        try:
            value = cipher.decrypt(ticket.encode(), ttl=600).decode()
        except InvalidToken:
            value = ""
        if not value.startswith("reauthorize:"):
            raise ApiError(400, "BAD_STATE", "Yêu cầu đổi quyền đã hết hạn")
        return value.removeprefix("reauthorize:")

    @app.post("/api/v1/auth/reauthorize")
    async def reauthorize(request: Request):
        async with db.start_lock:
            grant = await current_grant(request)
            await ensure_idle(grant.account_id)
            ticket = cipher.encrypt(f"reauthorize:{session_key(grant)}".encode()).decode()
        return {"connectUrl": "/api/connect/start?" + urlencode({"mode": "popup", "reauthorize": ticket})}

    @app.get("/api/connect/start")
    async def connect_start(mode: str = "", reauthorize: str = ""):
        prefix = "r." if reauthorize else "a." if mode == "add-account" else ""
        state = prefix + secrets.token_urlsafe(24)
        params = {"app": settings.agent_client_id, "state": state}
        if reauthorize:
            grant = await grant_from_key(reauth_key(reauthorize))
            await ensure_idle(grant.account_id)
            params.update(accountId=grant.account_id, scopes=",".join(grant.scopes),
                          limits=json.dumps(grant.limits, separators=(",", ":")))
        query = urlencode(params)
        path = f"/connect-agent?{query}"
        if state.startswith("a."):
            path = "/authentication/login?" + urlencode({"redirect": path})
        response = RedirectResponse(f"{web_url}{path}", status_code=303)
        cookie(response, "connect_state", state, 600)
        if mode == "popup":
            cookie(response, "connect_mode", reauthorize or "popup", 600)
        else:
            response.delete_cookie("connect_mode")
        return response

    @app.get("/api/connect/callback")
    async def connect_callback(request: Request, state: str = "", code: str = ""):
        expected = request.cookies.get("connect_state", "")
        if not expected or not secrets.compare_digest(expected.encode(), state.encode()):
            raise ApiError(400, "BAD_STATE", "Yêu cầu kết nối không hợp lệ, hãy thử lại")
        mode = request.cookies.get("connect_mode", "")
        is_popup = bool(mode)
        # This is a page the user lands on: send a refusal or a bad code back to the Console, not as raw JSON.
        failed = RedirectResponse("/?error=connect", status_code=303)
        if not code:
            return failed
        async with db.start_lock:
            previous = None
            if state.startswith("r."):
                previous = await grant_from_key(reauth_key(mode))
                await ensure_idle(previous.account_id)
            try:
                if exchange is not None:
                    info = await exchange(code)
                else:
                    info = await AgentApiClient.exchange_code(
                        settings.platform_base_url, settings.agent_client_id, settings.agent_client_secret, code,
                        previous_token=cipher.decrypt(previous.token_enc.encode()).decode() if previous else None)
            except PlatformError:
                return failed
            if previous and info.account_id != previous.account_id:
                raise ApiError(403, "ACCOUNT_MISMATCH", "Hãy đăng nhập đúng tài khoản để đổi quyền")
            async with db.session.begin() as s:
                if previous:
                    grant = await s.get(Grant, previous.id)
                    grant.session_version = (grant.session_version or 0) + 1
                else:
                    grant = Grant(id=uuid.uuid4().hex, account_id=info.account_id, session_version=0)
                    s.add(grant)
                grant.token_enc = cipher.encrypt(info.grant_token.encode()).decode()
                grant.scopes, grant.limits, grant.expires_at = info.scopes, info.limits, info.expires_at
                await s.flush()
        session_token = cipher.encrypt(session_key(grant).encode()).decode()
        if is_popup:
            # Same-origin postMessage back to the LiveHunt iframe opener; host platform never sees sessionToken.
            payload_json = json.dumps({"type": "livehunt:connected", "sessionToken": session_token})
            html = (
                "<!doctype html><html lang='vi'><head><meta charset='utf-8'><title>Đã kết nối Mo:Live</title></head>"
                "<body style='font-family:system-ui;padding:24px;text-align:center'>"
                "<p>✅ Đã kết nối tài khoản với Mo:Live! Cửa sổ này sẽ tự đóng...</p>"
                f"<script>try{{if(window.opener){{window.opener.postMessage({payload_json}, window.location.origin);}}}}catch(e){{}}setTimeout(function(){{window.close();}},300);</script>"
                "</body></html>"
            )
            response = HTMLResponse(html)
        else:
            response = RedirectResponse("/", status_code=303)
        accounts = saved_accounts(request)
        if (state.startswith("a.") and accounts) or (previous and grant.account_id in accounts):
            remember(response, accounts, grant, session_token)
        elif not previous:
            response.delete_cookie("buyer_sessions", secure=True, httponly=True, samesite="lax")
        cookie(response, "session", session_token, SESSION_SECONDS)
        response.delete_cookie("connect_state")
        response.delete_cookie("connect_mode")
        return response

    @app.get("/api/me")
    async def me(grant: Grant = Depends(current_grant)):
        client = client_for(grant)
        try:
            has_address = bool((await client.get_default_address()).get("hasDefault"))
        except PlatformError as error:
            if error.status == 401:
                raise
            has_address = None  # unknown: do not nag the user over a platform hiccup
        finally:
            await client.aclose()
        supported_fn = getattr(runtime, "supported_payment_methods", None)
        supported = supported_fn(grant.limits) if callable(supported_fn) else ["COD"]
        return {"accountId": grant.account_id, "scopes": grant.scopes, "limits": grant.limits,
                "supportedPaymentMethods": supported,
                "expiresAt": grant.expires_at, "hasDefaultAddress": has_address}

    # ---- tasks ---------------------------------------------------------

    def check_grant(permissions: Permissions, max_total_vnd: int, close_mode: str, grant: Grant):
        """A task may never exceed the connection it runs under, at draft time and again at start."""
        for name, scope in SCOPE_FOR.items():
            if getattr(permissions, name) and scope not in grant.scopes:
                raise ApiError(400, "PERMISSION_NOT_GRANTED", f"Kết nối hiện tại không có quyền {scope}")
        limit = grant.limits.get("maxOrderTotalVnd")
        if limit is not None and max_total_vnd > limit:
            raise ApiError(400, "OVER_GRANT_LIMIT", f"Giá tối đa vượt giới hạn {limit:,}đ của kết nối")
        if close_mode == "auto_order" and not permissions.place_order:
            raise ApiError(400, "AUTO_ORDER_NEEDS_PERMISSION", "Tự đặt đơn cần quyền đặt đơn")

    async def own_task(task_id: str, grant: Grant, *, account_access: bool = False) -> Task:
        async with db.session() as s:
            task = await account_task(s, task_id, grant.account_id)
        if task is None or (task.grant_id != grant.id and not account_access):
            raise ApiError(404, "NOT_FOUND", "Không có task này")
        return task

    async def status_of(task: Task) -> tuple[str, dict]:
        """The runtime's checkpoint is the truth; the table only keeps a summary for lists."""
        state = await runtime.get_state(task.task_id)
        # A cancel happens outside the graph, whose checkpoint keeps saying ORDERED.
        if task.status == "CANCELLED":
            return "CANCELLED", state or {}
        if state is None:
            # Started but unknown to the runtime (lost on restart): it is over, not running forever.
            state, status = {}, task.status if task.status in NOT_RUNNING else "ENDED"
        else:
            status = str(state.get("status", task.status))
        if status != task.status:
            async with db.session.begin() as s:
                (await s.get(Task, task.task_id)).status = status
        return status, state

    @app.post("/api/tasks/draft")
    async def draft_task(body: DraftBody, grant: Grant = Depends(current_grant)):
        check_grant(body.permissions, body.max_total_vnd, body.close_mode, grant)

        delegation = body.payment_delegation
        if delegation:
            supported = getattr(runtime, "supported_payment_methods", lambda limits: ["COD"])(grant.limits)
            if (body.close_mode != "auto_order" or delegation.max_amount_vnd > body.max_total_vnd
                    or delegation.method not in supported or not delegation.permits(delegation.method, 1, datetime.now(UTC))):
                raise ApiError(400, "INVALID_PAYMENT_DELEGATION")
        client = client_for(grant)
        available_categories: list = []
        try:
            live = await client.resolve_link(body.live_url)
            if live.type != "live" or not live.live_id:
                raise ApiError(400, "UNSUPPORTED_LINK", "Link live không đúng")
            if body.shop_url:
                shop = await client.resolve_link(body.shop_url)
                if shop.shop_id != live.shop_id:
                    raise ApiError(400, "SHOP_MISMATCH", "Link shop không phải shop của live này")
            list_cats = getattr(client, "list_categories", None)
            if callable(list_cats):
                try:
                    available_categories = list(await list_cats())
                except Exception:
                    available_categories = []
            if not available_categories:
                get_cart = getattr(client, "get_cart", None)
                if callable(get_cart):
                    try:
                        cart_items = await get_cart(live.live_id)
                        available_categories = sorted({i.category for i in cart_items if getattr(i, "category", None)})
                    except Exception:
                        available_categories = []
        finally:
            await client.aclose()

        now = time.monotonic()
        mine = [at for at in recent_drafts.get(grant.account_id, []) if now - at < 600]
        if len(mine) >= settings.drafts_per_account_per_10_min:
            raise ApiError(429, "TOO_MANY_DRAFTS", "Bạn đã xem lại task quá nhiều lần, thử lại sau ít phút")
        if grant.account_id in drafting or len(drafting) >= settings.drafts_at_once:
            raise ApiError(429, "BUSY", "Hệ thống đang bận phân tích yêu cầu, thử lại sau vài giây")
        recent_drafts[grant.account_id] = [*mine, now]
        drafting.add(grant.account_id)
        try:
            parse_params = inspect.signature(runtime.parse_request).parameters
            if "available_categories" in parse_params:
                parsed = await runtime.parse_request(
                    body.text,
                    body.max_total_vnd,
                    available_categories=available_categories,
                )
            else:
                parsed = await runtime.parse_request(body.text, body.max_total_vnd)
        finally:
            drafting.discard(grant.account_id)
        opts = body.scenario_options or {}
        perms = body.permissions.model_copy(update={"ask_seller": False}) if opts.get("no_ask") else body.permissions
        from livedeal.llm import price_limits
        text_total, unit_price = price_limits(body.text)
        task = ShoppingTask(
            task_id=f"task_{uuid.uuid4().hex}", live_id=live.live_id, shop_id=live.shop_id,
            product=ProductQuery(query=parsed.product_query, category=parsed.category),
            hard=HardConstraints(max_total_vnd=min(body.max_total_vnd, text_total or body.max_total_vnd), max_unit_price_vnd=unit_price, specs=parsed.specs), soft=parsed.soft,
            quantity=body.quantity, close_mode=body.close_mode, permissions=perms,
            limits=Limits(max_mission_questions=body.max_mission_questions),
            payment_delegation=body.payment_delegation, deadline_at=body.deadline_at,
            shared_household_size=body.shared_household_size,
            unresolved_requirements=parsed.unresolved_requirements,
            buyer_facts=[*parsed.buyer_facts, *(buyer_statement(v) for v in body.public_statements)])
        stored = task.model_dump(mode="json", by_alias=True) | {
            "deadlineAt": body.deadline_at.isoformat() if body.deadline_at else None,
            "clarifications": parsed.clarifications, "liveUrl": body.live_url, "text": body.text}
        if opts:
            stored["scenarioOptions"] = opts
        async with db.session.begin() as s:
            s.add(Task(task_id=task.task_id, grant_id=grant.id, task=stored, status="DRAFT"))
        return {"task": stored, "clarifications": parsed.clarifications}

    @app.get("/api/tasks")
    async def list_tasks(grant: Grant = Depends(current_grant)):
        async with db.session() as s:
            rows = (await s.scalars(select(Task).join(Grant, Grant.id == Task.grant_id)
                                    .where(Grant.account_id == grant.account_id)
                                    .order_by(Task.created_at.desc()).limit(20))).all()
        return {"tasks": [{"taskId": r.task_id, "text": r.task.get("text"),
                           "status": r.status if r.status in NOT_RUNNING else (await status_of(r))[0]} for r in rows]}

    @app.post("/api/tasks/{task_id}/start", status_code=202)
    async def start_task(task_id: str, grant: Grant = Depends(current_grant)):
        async with db.start_lock:
            await grant_from_key(session_key(grant))
            task = await own_task(task_id, grant, account_access=True)
            if task.status != "DRAFT":
                raise ApiError(409, "ALREADY_STARTED", "Task đã được bắt đầu")
            if task.task.get("clarifications"):
                raise ApiError(409, "CLARIFICATIONS_PENDING", "Còn câu cần làm rõ")
            async with db.session() as s:
                active = (await s.execute(select(Task, Grant.account_id).join(Grant, Grant.id == Task.grant_id)
                                          .where(Task.status.not_in(NOT_RUNNING)))).all()
            running = 0
            for other, account_id in active:
                if (await status_of(other))[0] in NOT_RUNNING:
                    continue
                if account_id == grant.account_id:
                    raise ApiError(409, "TASK_RUNNING", "Tài khoản đang có một task chạy")
                running += 1
            if running >= MAX_RUNNING_TASKS:
                raise ApiError(409, "SYSTEM_BUSY", "Đang có quá nhiều task chạy, thử lại sau ít phút")

            shopping = ShoppingTask.model_validate(task.task)
            check_grant(shopping.permissions, shopping.hard.max_total_vnd, shopping.close_mode, grant)
            authorize_context(shopping)
            deadline = task.task.get("deadlineAt")
            opts = task.task.get("scenarioOptions") or {}
            deadline_dt = datetime.fromisoformat(deadline) if deadline else None
            if deadline_dt is not None and deadline_dt <= datetime.now(deadline_dt.tzinfo or UTC):
                raise ApiError(409, "DEADLINE_PASSED", "Hạn của task đã qua, hãy tạo lại task")
            # Bind a resumed draft to the credentials actually admitted to execute it.
            if task.grant_id != grant.id:
                async with db.session.begin() as s:
                    (await s.get(Task, task_id)).grant_id = grant.id
            if opts.get("no_listen"):
                try:
                    await runtime.start(shopping, grant.id, deadline_dt, no_listen=True)
                except TypeError:
                    await runtime.start(shopping, grant.id, deadline_dt)
            else:
                await runtime.start(shopping, grant.id, deadline_dt)
            async with db.session.begin() as s:
                started = await s.get(Task, task_id)
                started.task = {**started.task, "buyerFacts": shopping.model_dump(mode="json", by_alias=True)["buyerFacts"]}
                started.status = "WATCHING"
        return {"taskId": task_id}

    async def act(task_id: str, grant: Grant, payload: dict):
        reduction = payload["type"] in {"USER_STOPPED", "REVOKE_PAYMENT_DELEGATION"}
        task = await own_task(task_id, grant, account_access=reduction)
        if task.status == "DRAFT":
            raise ApiError(409, "NOT_STARTED", "Task chưa bắt đầu")
        # Only queued here; the result shows up in the timeline.
        await runtime.submit_user_action(task_id, payload)
        return {"taskId": task_id}

    @app.put("/api/tasks/{task_id}/buyer-facts/{fact_id}")
    async def set_disclosure(task_id: str, fact_id: str, body: DisclosureChange, grant: Grant = Depends(current_grant)):
        async with db.start_lock:
            row = await own_task(task_id, grant)
            if row.status == "DRAFT":
                owned = task_facts(ShoppingTask.model_validate(row.task))
                if fact_id not in owned:
                    raise ApiError(404, "UNKNOWN_FACT")
                owned[fact_id] = owned[fact_id].model_copy(update={"public_text": body.public_text})
                async with db.session.begin() as session:
                    stored = await session.get(Task, task_id)
                    stored.task = {**stored.task, "buyerFacts": [f.model_dump(by_alias=True) for f in owned.values()]}
                return {"taskId": task_id}
            return await act(task_id, grant, {"type": "BUYER_DISCLOSURE_CHANGED", "fact_id": fact_id,
                                             "public_text": body.public_text})

    @app.delete("/api/tasks/{task_id}/payment-delegation", status_code=202)
    async def revoke_payment(task_id: str, grant: Grant = Depends(current_grant)):
        return await act(task_id, grant, {"type": "REVOKE_PAYMENT_DELEGATION"})

    @app.post("/api/tasks/{task_id}/stop", status_code=202)
    async def stop_task(task_id: str, grant: Grant = Depends(current_grant)):
        return await act(task_id, grant, {"type": "USER_STOPPED"})

    @app.post("/api/tasks/{task_id}/confirm", status_code=202)
    async def confirm(task_id: str, body: CardBody, grant: Grant = Depends(current_grant)):
        return await act(
            task_id,
            grant,
            {"type": "USER_CONFIRMED", "card_id": body.card_id, "payment_method": body.payment_method},
        )

    @app.post("/api/tasks/{task_id}/reject", status_code=202)
    async def reject(task_id: str, body: CardBody, grant: Grant = Depends(current_grant)):
        return await act(task_id, grant, {"type": "USER_REJECTED", "card_id": body.card_id})

    @app.post("/api/tasks/{task_id}/answer", status_code=202)
    async def answer(task_id: str, body: AnswerBody, grant: Grant = Depends(current_grant)):
        permission = body.grant_permission
        # A permission given mid-task can never exceed what the connection allows.
        if permission and SCOPE_FOR.get(permission) not in grant.scopes:
            raise ApiError(400, "PERMISSION_NOT_GRANTED", "Kết nối không có quyền này")
        return await act(task_id, grant, {"type": "USER_ANSWERED", **body.model_dump()})

    async def inject_seller_speech(task_id: str, body: SpeechBody, grant: Grant = Depends(current_grant)):
        """Injects pre-transcribed seller speech into the task's inbox (used by B9 Scenario Runner)."""
        task = await own_task(task_id, grant)
        if task.status == "DRAFT":
            raise ApiError(409, "NOT_STARTED", "Task chưa bắt đầu")
        submit_speech = getattr(runtime, "submit_speech", None)
        if submit_speech is None:
            raise ApiError(501, "SPEECH_INJECT_UNSUPPORTED", "Runtime không hỗ trợ nạp lời người bán")
        await submit_speech(task_id, body.text, product_id=body.product_id, occurred_at=body.occurred_at)
        return {"taskId": task_id}

    # Whoever can call this decides what "the seller said", so it exists only when switched on for testing.
    if settings.allow_speech_injection:
        app.post("/api/tasks/{task_id}/seller-speech", status_code=202)(inject_seller_speech)

    @app.post("/api/tasks/{task_id}/orders/{order_id}/cancel")
    async def cancel_order(task_id: str, order_id: str, body: CancelBody | None = None,
                           grant: Grant = Depends(current_grant)):
        task = await own_task(task_id, grant)
        if "order" not in grant.scopes:
            raise ApiError(403, "PERMISSION_NOT_GRANTED", "Kết nối không có quyền huỷ đơn")
        if task.status == "CANCELLED":
            raise ApiError(409, "ORDER_ALREADY_CANCELLED", "Đơn hàng này đã được hủy trước đó")
        client = client_for(grant)
        try:
            get_order_fn = getattr(client, "get_order", None)
            if callable(get_order_fn):
                try:
                    existing = await get_order_fn(order_id)
                except PlatformError as err:
                    if err.status == 404 or err.code == "NOT_FOUND":
                        raise ApiError(404, "ORDER_NOT_FOUND", "Đơn hàng không còn tồn tại trên hệ thống") from None
                    raise
                if existing.status == "Cancelled":
                    async with db.session.begin() as s:
                        row = await s.get(Task, task.task_id)
                        if row is not None:
                            row.status = "CANCELLED"
                    raise ApiError(409, "ORDER_ALREADY_CANCELLED", "Đơn hàng này đã được hủy trước đó")
                if existing.status in NON_CANCELLABLE_ORDER_STATUSES:
                    raise ApiError(409, "ORDER_NOT_CANCELLABLE", "Đơn đã giao cho vận chuyển, không huỷ được")

            result = await client.cancel_order(
                order_id,
                f"cancel:{order_id}",
                reason=(body.reason if body else "Người dùng huỷ trên Mo:Live"),
            )
        finally:
            await client.aclose()
        async with db.session.begin() as s:
            row = await s.get(Task, task.task_id)
            if row is not None:
                row.status = "CANCELLED"
        return result

    @app.get("/api/tasks/{task_id}/trace")
    async def task_trace(task_id: str, grant: Grant = Depends(current_grant)):
        await own_task(task_id, grant, account_access=True)
        return {"trace": await trace.list(task_id)}

    @app.get("/api/tasks/{task_id}")
    async def show_task(task_id: str, grant: Grant = Depends(current_grant)):
        task = await own_task(task_id, grant, account_access=True)
        status, state = await status_of(task)
        shown = {key: state[key] for key in STATE_KEYS if key in state}
        view = jsonable_encoder({**shown, "status": status}, by_alias=False)
        view = present(task.task, view)
        if not state and status == "ENDED":
            view["notes"] = [LOST]
        if state.get("buyer_facts") is not None:
            owned = state["buyer_facts"]
        else:
            owned = [f.model_dump(by_alias=True) for f in task_facts(ShoppingTask.model_validate(task.task)).values()] if task.task.get("product") and task.task.get("taskId") else task.task.get("buyerFacts", [])
        return view | {"task": {**task.task, "buyerFacts": owned}}

    @app.get("/api/tasks/{task_id}/timeline")
    async def timeline(task_id: str, request: Request, grant: Grant = Depends(current_grant)):
        task = await own_task(task_id, grant, account_access=True)

        async def rows():
            last_id, last_text = 0, None
            while not await request.is_disconnected():
                try:
                    await current_grant(request)
                except ApiError:
                    return
                # Status first, so rows written just before the task finished are still sent.
                status = (await status_of(task))[0]
                task.status = status
                async with db.session() as s:
                    new = (await s.scalars(select(Trace).where(Trace.task_id == task_id, Trace.id > last_id)
                                           .order_by(Trace.id))).all()
                for row in new:
                    last_id = row.id
                    text = describe(row.node, row.reason_code, row.evidence, row.data)
                    # The same sentence again adds nothing: a live repeats "product changed" often.
                    if text is None or text == last_text:
                        continue
                    last_text = text
                    at = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
                    entry = {"at": at.isoformat(), "text": text, "node": row.node, "reason_code": row.reason_code}
                    yield f"data: {json.dumps(entry, ensure_ascii=False)}\n\n"
                if status in FINISHED:
                    yield "event: end\ndata: {}\n\n"
                    return
                yield ": keep-alive\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(rows(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ---- LiveHunt Public Client API (/api/v1/*) ------------------------

    from livedeal.chat_api import register_chat_routes

    register_chat_routes(app, db=db, runtime=runtime, resolve_grant=current_grant, client_for=client_for,
                         platform_url=web_url)

    # ---- pages & SDK ---------------------------------------------------

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "widget.html")

    @app.get("/widget")
    async def widget():
        return FileResponse(STATIC / "widget.html")

    @app.get("/console")
    async def console_legacy():
        return FileResponse(STATIC / "index.html")

    @app.get("/sdk/livehunt.js")
    async def sdk_script():
        return FileResponse(
            STATIC / "sdk" / "livehunt.js",
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
