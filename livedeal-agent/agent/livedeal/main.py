"""`uvicorn livedeal.main:app --port 8100`.

LIVEDEAL_STUB=1 runs the Console with a fake platform and a scripted agent, so the screens can be tried
before AgentApi (A7-A10) and the runtime (B4, B7) exist. It never touches a real account.
"""
import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

if sys.platform == "win32":
    # psycopg async (AsyncPostgresSaver) does not support ProactorEventLoop on Windows.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from livedeal.config import Settings
from livedeal.console_api import ApiError, RequestDraft, create_app
from livedeal.console_runtime import LiveConsoleRuntime
from livedeal.db import Database, TraceLogger
from livedeal.models import GrantInfo, ResolvedLink, ShoppingTask, SpecConstraint


def money(value: int) -> str:
    return f"{value:,}".replace(",", ".") + "đ"


class UnavailableRuntime:
    """Stands in until the real runtime is wired: the Console can connect but not run tasks."""

    def _fail(self):
        raise ApiError(503, "RUNTIME_UNAVAILABLE", "Phần chạy Agent chưa được nối")

    async def parse_request(self, text, max_total_vnd):
        self._fail()

    async def start(self, task, grant_id, deadline_at):
        self._fail()

    async def submit_user_action(self, task_id, payload):
        self._fail()

    async def get_state(self, task_id):
        return None


class StubPlatform:
    async def exchange(self, code):
        return GrantInfo(grant_token="stub-grant", account_id="stub-buyer",
                         scopes=["live.read", "live.comment", "cart.write", "order"],
                         limits={"maxOrderTotalVnd": 2_000_000}, expires_at=datetime.now(UTC) + timedelta(days=1))

    async def resolve_link(self, url):
        return ResolvedLink(type="live", live_id="stub-live", shop_id="stub-shop", status="live")

    async def get_default_address(self):
        return {"hasDefault": True}

    async def aclose(self):
        pass


class StubRuntime:
    """Plays the demo story: ask the seller, hear the answer, propose, order on confirm."""

    def __init__(self, db: Database, step_seconds: float = 2.0):
        self.trace, self.step, self.states, self.jobs = TraceLogger(db), step_seconds, {}, {}

    async def parse_request(self, text, max_total_vnd):
        return RequestDraft(product_query="nồi chiên không dầu", category="noi_chien_khong_dau",
                            specs=[SpecConstraint(key="capacity_liter", op=">=", value=5)])

    async def _log(self, task_id, node, code, message):
        await self.trace.log(task_id, node, code, [message], {}, None)

    async def start(self, task: ShoppingTask, grant_id: str, deadline_at: datetime | None):
        self.states[task.task_id] = {"status": "WATCHING", "evaluation": {"Dung tích ≥ 5 lít": "UNKNOWN", "Trong ngân sách": "UNKNOWN"}}
        self.jobs[task.task_id] = asyncio.create_task(self._story(task.task_id, task.hard.max_total_vnd))

    async def _story(self, task_id, budget):
        state = self.states[task_id]
        await self._log(task_id, "perceive", "PINNED", "[Giả lập] Ghim AF-500 giá 1.590.000đ")
        await asyncio.sleep(self.step)
        state["status"], state["candidate"] = "WAITING_REPLY", "Nồi chiên AF-500"
        await self._log(task_id, "act", "ASK_SELLER", "[Giả lập] 🤖 Shop ơi, AF-500 dung tích bao nhiêu lít ạ?")
        await asyncio.sleep(self.step)
        await self._log(task_id, "perceive", "SELLER_SPEECH", "[Giả lập] Người bán nói: “năm phẩy năm lít”")
        total = 1_610_000
        state["evaluation"] = {"Dung tích ≥ 5 lít": "PASS", "Trong ngân sách": "PASS" if total <= budget else "FAIL"}
        if total > budget:
            state["status"] = "WATCHING"
            await self._log(task_id, "decide", "OVER_BUDGET", f"[Giả lập] Tổng {money(total)} vượt giá tối đa")
            return
        state["status"] = "AWAITING_CONFIRMATION"
        state["card"] = {"card_id": f"card-{task_id}", "name": "Nồi chiên AF-500", "total": total}
        await self._log(task_id, "act", "PROPOSE", f"[Giả lập] Đạt mọi điều kiện, tổng {money(total)} — chờ bạn xác nhận")

    async def submit_user_action(self, task_id, payload):
        state = self.states.get(task_id)
        if state is None or state["status"] in ("ORDERED", "ENDED"):
            return
        kind, card = payload["type"], state.get("card")
        if kind == "USER_STOPPED":
            if job := self.jobs.get(task_id):
                job.cancel()
            state.pop("card", None)
            state["status"] = "ENDED"
            await self._log(task_id, "act", "STOPPED", "Bạn đã dừng task")
        elif card and payload.get("card_id") == card["card_id"]:
            state.pop("card")
            if kind == "USER_CONFIRMED":
                state["status"], state["order"] = "ORDERED", {"order_code": "STUB-0001", "total": card["total"]}
                await self._log(task_id, "act", "ORDERED", "[Giả lập] Đã đặt đơn COD STUB-0001")
            else:
                state["status"] = "WATCHING"
                await self._log(task_id, "act", "REJECTED", "Bạn đã từ chối đề xuất")

    async def get_state(self, task_id):
        return self.states.get(task_id)


def build_app() -> FastAPI:
    settings = Settings()
    stub = os.environ.get("LIVEDEAL_STUB") == "1"
    if not settings.token_enc_key:
        if not stub:
            raise RuntimeError("TOKEN_ENC_KEY is not set (Fernet key, see .env.example)")
        settings.token_enc_key = Fernet.generate_key().decode()
    db = Database(settings.database_url)
    web_url = os.environ.get("PLATFORM_WEB_URL") or None
    if not stub:
        return create_app(settings, db, LiveConsoleRuntime(settings, db), web_url=web_url)

    platform = StubPlatform()
    app = create_app(settings, db, StubRuntime(db), exchange=platform.exchange,
                     platform=lambda token: platform, web_url="/")

    @app.get("/connect-agent")
    async def stub_consent(state: str):
        return RedirectResponse("/api/connect/callback?" + urlencode({"code": "stub", "state": state}), status_code=303)

    return app


app = build_app()
