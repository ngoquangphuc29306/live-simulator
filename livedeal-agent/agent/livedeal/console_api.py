"""Agent Console API (spec 8.9). The signed-in user is the platform grant held in an encrypted cookie."""
import asyncio
import json
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from livedeal.config import Settings
from livedeal.db import Database, Grant, Task, TraceLogger
from livedeal.models import HardConstraints, Permissions, ProductQuery, ShoppingTask, SpecConstraint
from livedeal.platform_client import AgentApiClient, PlatformError

STATIC = Path(__file__).parent / "static"
SESSION_SECONDS = 7 * 24 * 3600
MAX_RUNNING_TASKS = 10  # whole system (spec 11)
NOT_RUNNING = {"DRAFT", "ORDERED", "CANCELLED", "ENDED"}
FINISHED = {"ORDERED", "CANCELLED", "ENDED"}
SCOPE_FOR = {"ask_seller": "live.comment", "add_to_cart": "cart.write", "place_order": "order", "claim_voucher": "voucher.claim"}
STATE_KEYS = ("status", "evaluation", "candidate", "card", "question_for_user", "order", "reasons")


class RequestDraft(BaseModel):
    """What the model may extract from the free text (B4); everything else comes from the form."""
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
    text: str = Field(min_length=1, max_length=500)
    live_url: str = Field(max_length=500)
    shop_url: str | None = Field(default=None, max_length=500)
    quantity: int = Field(default=1, ge=1, le=99)
    max_total_vnd: int = Field(gt=0)
    close_mode: Literal["auto_order", "confirm_first"]
    permissions: Permissions
    deadline_at: datetime | None = None


class CardBody(BaseModel):
    card_id: str


class AnswerBody(BaseModel):
    question_id: str
    answer: str = Field(max_length=500)
    grant_permission: str | None = None


class SpeechBody(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    product_id: str | None = Field(default=None, alias="productId")
    occurred_at: datetime | None = Field(default=None, alias="occurredAt")

    model_config = {"populate_by_name": True}


class CancelBody(BaseModel):
    reason: str = Field(default="Người dùng huỷ trên LiveDeal Console", max_length=300)


def create_app(settings: Settings, db: Database, runtime: ConsoleRuntime, *, exchange=None, platform=None,
               web_url: str | None = None) -> FastAPI:
    """`web_url` is where the platform's /connect-agent page lives; it equals the API host once deployed."""
    exchange = exchange or (lambda code: AgentApiClient.exchange_code(
        settings.platform_base_url, settings.agent_client_id, settings.agent_client_secret, code))
    platform = platform or (lambda token: AgentApiClient(settings.platform_base_url, settings.agent_client_id, token))
    web_url = (web_url or settings.platform_base_url).rstrip("/")
    cipher = Fernet(settings.token_enc_key)
    trace = TraceLogger(db)
    # shortcut: one Console process; the one-task-per-account check needs a database lock to run several.
    start_lock = asyncio.Lock()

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

    app = FastAPI(title="LiveDeal Console", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(ApiError)
    async def api_error(_, error: ApiError):
        return JSONResponse({"code": error.code, "message": error.message}, status_code=error.status)

    @app.exception_handler(PlatformError)
    async def platform_error(_, error: PlatformError):
        status = error.status if error.status in (400, 401, 403, 404, 409, 429) else 502
        return JSONResponse({"code": error.code, "message": "Nền tảng trả lỗi"}, status_code=status)

    @app.middleware("http")
    async def json_only(request: Request, call_next):
        # A cross-site page can post a form with our cookie, but not application/json without CORS.
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and \
                not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"code": "JSON_REQUIRED", "message": "Chỉ nhận JSON"}, status_code=415)
        return await call_next(request)

    # ---- session -------------------------------------------------------

    async def current_grant(request: Request) -> Grant:
        try:
            grant_id = cipher.decrypt(request.cookies.get("session", "").encode(), ttl=SESSION_SECONDS).decode()
        except InvalidToken:
            raise ApiError(401, "NOT_CONNECTED", "Chưa kết nối với nền tảng") from None
        async with db.session() as s:
            grant = await s.get(Grant, grant_id)
        if grant is None or grant.expires_at <= datetime.now(UTC):
            raise ApiError(401, "NOT_CONNECTED", "Phiên kết nối đã hết hạn")
        return grant

    def client_for(grant: Grant):
        return platform(cipher.decrypt(grant.token_enc.encode()).decode())

    def cookie(response, name: str, value: str, max_age: int):
        response.set_cookie(name, value, max_age=max_age, httponly=True, secure=True, samesite="lax")

    @app.get("/api/connect/start")
    async def connect_start():
        state = secrets.token_urlsafe(24)
        query = urlencode({"app": settings.agent_client_id, "state": state})
        response = RedirectResponse(f"{web_url}/connect-agent?{query}", status_code=303)
        cookie(response, "connect_state", state, 600)
        return response

    @app.get("/api/connect/callback")
    async def connect_callback(request: Request, state: str = "", code: str = ""):
        expected = request.cookies.get("connect_state", "")
        if not expected or not secrets.compare_digest(expected.encode(), state.encode()):
            raise ApiError(400, "BAD_STATE", "Yêu cầu kết nối không hợp lệ, hãy thử lại")
        # This is a page the user lands on: send a refusal or a bad code back to the Console, not as raw JSON.
        failed = RedirectResponse("/?error=connect", status_code=303)
        if not code:
            return failed
        try:
            info = await exchange(code)
        except PlatformError:
            return failed
        grant = Grant(id=uuid.uuid4().hex, account_id=info.account_id,
                      token_enc=cipher.encrypt(info.grant_token.encode()).decode(),
                      scopes=info.scopes, limits=info.limits, expires_at=info.expires_at)
        async with db.session.begin() as s:
            s.add(grant)
            await s.flush()
            # A new connection of the same account takes over its tasks, or a running one could never be stopped.
            older = select(Grant.id).where(Grant.account_id == info.account_id, Grant.id != grant.id)
            await s.execute(update(Task).where(Task.grant_id.in_(older)).values(grant_id=grant.id))
        response = RedirectResponse("/", status_code=303)
        cookie(response, "session", cipher.encrypt(grant.id.encode()).decode(), SESSION_SECONDS)
        response.delete_cookie("connect_state")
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
        return {"accountId": grant.account_id, "scopes": grant.scopes, "limits": grant.limits,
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

    async def own_task(task_id: str, grant: Grant) -> Task:
        async with db.session() as s:
            task = await s.get(Task, task_id)
        if task is None or task.grant_id != grant.id:
            raise ApiError(404, "NOT_FOUND", "Không có task này")
        return task

    async def status_of(task: Task) -> tuple[str, dict]:
        """The runtime's checkpoint is the truth; the table only keeps a summary for lists."""
        state = await runtime.get_state(task.task_id)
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

        client = client_for(grant)
        try:
            live = await client.resolve_link(body.live_url)
            if live.type != "live" or not live.live_id:
                raise ApiError(400, "UNSUPPORTED_LINK", "Link live không đúng")
            if body.shop_url:
                shop = await client.resolve_link(body.shop_url)
                if shop.shop_id != live.shop_id:
                    raise ApiError(400, "SHOP_MISMATCH", "Link shop không phải shop của live này")
        finally:
            await client.aclose()

        parsed = await runtime.parse_request(body.text, body.max_total_vnd)
        task = ShoppingTask(
            task_id=f"task_{uuid.uuid4().hex}", live_id=live.live_id, shop_id=live.shop_id,
            product=ProductQuery(query=parsed.product_query, category=parsed.category),
            hard=HardConstraints(max_total_vnd=body.max_total_vnd, specs=parsed.specs), soft=parsed.soft,
            quantity=body.quantity, close_mode=body.close_mode, permissions=body.permissions)
        stored = task.model_dump(mode="json", by_alias=True) | {
            "deadlineAt": body.deadline_at.isoformat() if body.deadline_at else None,
            "clarifications": parsed.clarifications, "liveUrl": body.live_url, "text": body.text}
        async with db.session.begin() as s:
            s.add(Task(task_id=task.task_id, grant_id=grant.id, task=stored, status="DRAFT"))
        return {"task": stored, "clarifications": parsed.clarifications}

    @app.get("/api/tasks")
    async def list_tasks(grant: Grant = Depends(current_grant)):
        async with db.session() as s:
            rows = (await s.scalars(select(Task).where(Task.grant_id == grant.id)
                                    .order_by(Task.created_at.desc()).limit(20))).all()
        return {"tasks": [{"taskId": r.task_id, "text": r.task.get("text"),
                           "status": r.status if r.status in NOT_RUNNING else (await status_of(r))[0]} for r in rows]}

    @app.post("/api/tasks/{task_id}/start", status_code=202)
    async def start_task(task_id: str, grant: Grant = Depends(current_grant)):
        async with start_lock:
            task = await own_task(task_id, grant)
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
            deadline = task.task.get("deadlineAt")
            await runtime.start(shopping, grant.id, datetime.fromisoformat(deadline) if deadline else None)
            async with db.session.begin() as s:
                (await s.get(Task, task_id)).status = "WATCHING"
        return {"taskId": task_id}

    async def act(task_id: str, grant: Grant, payload: dict):
        task = await own_task(task_id, grant)
        if task.status == "DRAFT":
            raise ApiError(409, "NOT_STARTED", "Task chưa bắt đầu")
        # Only queued here; the result shows up in the timeline.
        await runtime.submit_user_action(task_id, payload)
        return {"taskId": task_id}

    @app.post("/api/tasks/{task_id}/stop", status_code=202)
    async def stop_task(task_id: str, grant: Grant = Depends(current_grant)):
        return await act(task_id, grant, {"type": "USER_STOPPED"})

    @app.post("/api/tasks/{task_id}/confirm", status_code=202)
    async def confirm(task_id: str, body: CardBody, grant: Grant = Depends(current_grant)):
        return await act(task_id, grant, {"type": "USER_CONFIRMED", "card_id": body.card_id})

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

    @app.post("/api/tasks/{task_id}/seller-speech", status_code=202)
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

    @app.post("/api/tasks/{task_id}/orders/{order_id}/cancel")
    async def cancel_order(task_id: str, order_id: str, body: CancelBody | None = None,
                           grant: Grant = Depends(current_grant)):
        task = await own_task(task_id, grant)
        if "order" not in grant.scopes:
            raise ApiError(403, "PERMISSION_NOT_GRANTED", "Kết nối không có quyền huỷ đơn")
        client = client_for(grant)
        try:
            result = await client.cancel_order(
                order_id,
                f"cancel:{order_id}",
                reason=(body.reason if body else "Người dùng huỷ trên LiveDeal Console"),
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
        await own_task(task_id, grant)
        return {"trace": await trace.list(task_id)}

    @app.get("/api/tasks/{task_id}")
    async def show_task(task_id: str, grant: Grant = Depends(current_grant)):
        task = await own_task(task_id, grant)
        status, state = await status_of(task)
        shown = {key: state[key] for key in STATE_KEYS if key in state}
        return jsonable_encoder({**shown, "status": status}, by_alias=False) | {"task": task.task}

    @app.get("/api/tasks/{task_id}/timeline")
    async def timeline(task_id: str, request: Request, grant: Grant = Depends(current_grant)):
        task = await own_task(task_id, grant)

        async def rows():
            last_id = 0
            while not await request.is_disconnected():
                # Status first, so rows written just before the task finished are still sent.
                status = (await status_of(task))[0]
                task.status = status
                for last_id, entry in await trace.list_after(task_id, last_id):
                    yield f"data: {json.dumps(entry, ensure_ascii=False)}\n\n"
                if status in FINISHED:
                    yield "event: end\ndata: {}\n\n"
                    return
                yield ": keep-alive\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(rows(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ---- pages ---------------------------------------------------------

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
