"""`uvicorn livedeal.main:app --port 8100` (Linux, Docker).

On Windows add `--loop asyncio:SelectorEventLoop`: uvicorn creates a ProactorEventLoop there and ignores the
event loop policy, and psycopg (the task checkpoints) cannot run on it.

LIVEDEAL_STUB=1 runs the Console with a fake platform and a scripted agent, so the screens can be tried
before AgentApi (A7-A10) and the runtime (B4, B7) exist. It never touches a real account.
"""
import asyncio
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from livedeal.config import Settings
from livedeal.console_api import ApiError, RequestDraft, create_app
from livedeal.console_runtime import LiveConsoleRuntime
from livedeal.db import Database, TraceLogger
from livedeal.models import CartItem, Creator, GrantInfo, Live, ResolvedLink, ShoppingTask, SpecConstraint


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

    async def list_lives(self, *, status="live,scheduled", shop_id=None, host_id=None, q=None, limit=20):
        now = datetime.now(UTC)
        return [
            Live(live_id="stub-live", shop_id="stub-shop", shop_name="Bếp Nhà Lan",
                 host_id="stub-host-1", host_name="Lan Bếp KOC", title="Sale đồ bếp cuối tuần",
                 status="live", scheduled_start_time=now, started_at=now, tags=["gia-dung", "noi-chien"]),
            Live(live_id="stub-live-2", shop_id="stub-shop", shop_name="Bếp Nhà Lan",
                 host_id="stub-host-1", host_name="Lan Bếp KOC", title="Flash sale tối nay 20:00",
                 status="scheduled", scheduled_start_time=now + timedelta(hours=2), tags=["flash-sale"]),
        ]

    async def list_creators(self, *, q=None, limit=20):
        return [
            Creator(creator_id="stub-host-1", kind="host", name="Lan Bếp KOC", shop_id="stub-shop",
                    shop_name="Bếp Nhà Lan", rating=4.9, active_live_count=1, upcoming_live_count=1,
                    tags=["gia-dung", "noi-chien"]),
        ]

    async def get_live(self, live_id):
        for lv in await self.list_lives():
            if lv.live_id == live_id:
                return lv
        return (await self.list_lives())[0]

    async def get_cart(self, live_id):
        return [
            CartItem(live_product_id="stub-lp-1", product_id="stub-p-1", name="Nồi chiên không dầu AF-500",
                     category="noi_chien_khong_dau", attributes={}, price=1_590_000, original_price=1_890_000,
                     stock=5, is_pinned=True, version=1),
            CartItem(live_product_id="stub-lp-2", product_id="stub-p-2", name="Ấm siêu tốc K1",
                     category="am_sieu_toc", attributes={"capacity_liter": 1.7}, price=290_000,
                     original_price=350_000, stock=12, is_pinned=False, version=1),
        ]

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

    async def _log(self, task_id, node, code, message, data=None):
        await self.trace.log(task_id, node, code, [message] if message else [], data or {}, None)

    async def start(self, task: ShoppingTask, grant_id: str, deadline_at: datetime | None):
        self.states[task.task_id] = {
            "status": "WATCHING",
            "candidate": "Nồi chiên không dầu AF-500",
            "evaluation": {"Dung tích ≥ 5 lít": "UNKNOWN", "Trong ngân sách": "UNKNOWN"},
            "live_activity": {
                "live_id": task.live_id,
                "live_status": "live",
                "watching": True,
                "sse_connected": True,
                "audio_status": "connecting",
                "pinned_name": "Nồi chiên không dầu AF-500",
                "questions_asked": 0,
                "max_questions": task.limits.max_questions,
                "pending_question": None,
                "last_seller_speech": None,
            },
        }
        self.jobs[task.task_id] = asyncio.create_task(self._story(task.task_id, task.hard.max_total_vnd))

    async def _story(self, task_id, budget):
        state = self.states[task_id]
        act = state["live_activity"]
        await self._log(task_id, "perceive", "SNAPSHOT_APPLIED", "", {
            "live_title": "Sale đồ bếp cuối tuần", "live_status": "live", "pinned_name": "Nồi chiên không dầu AF-500",
        })
        await asyncio.sleep(0.5)
        act["audio_status"] = "listening"
        await self._log(task_id, "listener", "LISTENER_CONNECTED", "", {"room": "stub-room"})
        await asyncio.sleep(self.step)
        q_text = "Shop ơi, Nồi chiên không dầu AF-500 dung tích bao nhiêu lít ạ?"
        now = datetime.now(UTC)
        state["status"], state["candidate"] = "WAITING_REPLY", "Nồi chiên không dầu AF-500"
        act["questions_asked"] = 1
        act["pending_question"] = {
            "question_id": "stub-q1",
            "text": q_text,
            "item_name": "Nồi chiên không dầu AF-500",
            "asked_at": now.isoformat(),
            "timeout_at": (now + timedelta(seconds=45)).isoformat(),
        }
        await self._log(task_id, "gateway", "ASK_SELLER_SENT", "", {"text": q_text})
        await asyncio.sleep(self.step)
        speech_text = "Dạ mẫu AF-500 dung tích năm phẩy năm lít nha bạn ơi"
        act["pending_question"] = None
        act["last_seller_speech"] = speech_text
        await self._log(task_id, "perceive", "SPEECH_FACTS_EXTRACTED", f"s_1:{speech_text}", {
            "speech_text": speech_text, "answered_question": q_text, "extracted": ["capacity_liter=5.5"],
        })
        total = 1_610_000
        state["evaluation"] = {"Dung tích ≥ 5 lít": "PASS", "Trong ngân sách": "PASS" if total <= budget else "FAIL"}
        if total > budget:
            state["status"] = "WATCHING"
            await self._log(task_id, "decide", "OVER_BUDGET", f"[Giả lập] Tổng {money(total)} vượt giá tối đa")
            return
        state["status"] = "AWAITING_CONFIRMATION"
        state["card"] = {"card_id": f"card-{task_id}", "name": "Nồi chiên AF-500", "total": total}
        await self._log(task_id, "act", "PROPOSE_CARD", "", {"total": total})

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
            if isinstance(state.get("live_activity"), dict):
                state["live_activity"]["watching"] = False
                state["live_activity"]["audio_status"] = "stopped"
                state["live_activity"]["pending_question"] = None
            await self._log(task_id, "perceive", "USER_STOPPED", "Bạn đã dừng task")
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
