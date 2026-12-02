"""LiveHunt Public Client API (/api/v1/*) powering both the Embeddable Widget SDK and Headless SDK clients."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from livedeal.chat_orchestrator import ChatOrchestrator, build_worker_state_message
from livedeal.console_api import ApiError, FINISHED, describe
from livedeal.db import ChatSession, Database, Grant, Task, Trace
from livedeal.models import FavoriteCreator
from livedeal.platform_client import PlatformError
from livedeal.recommender import rank_creators, rank_lives

SESSION_SECONDS = 7 * 24 * 3600


class CreateSessionBody(BaseModel):
    session_id: str | None = Field(default=None, alias="sessionId")
    context: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class ActionPayload(BaseModel):
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class SendMessageBody(BaseModel):
    text: str | None = Field(default=None, max_length=800)
    action: ActionPayload | None = None
    context: dict[str, Any] | None = None


class FavoriteBody(BaseModel):
    creator_id: str = Field(alias="creatorId")
    kind: str = "host"
    name: str
    shop_id: str = Field(alias="shopId")
    shop_name: str = Field(alias="shopName")

    model_config = {"populate_by_name": True}


class StopTaskBody(BaseModel):
    session_id: str | None = Field(default=None, alias="sessionId")

    model_config = {"populate_by_name": True}


def format_chat_trace(node: str, reason_code: str, evidence: list[str], data: dict[str, Any]) -> str | None:
    """Formats live watching, audio listening, shop questions, and seller speech for real-time chat feedback."""
    data = data or {}
    evidence = evidence or []
    quote = data.get("speech_text") or (evidence[0].split(":", 1)[-1] if evidence else "")

    if (node, reason_code) == ("perceive", "SNAPSHOT_APPLIED"):
        title = data.get("live_title")
        pinned = data.get("pinned_name")
        if data.get("live_status") == "scheduled":
            return f"🗓️ Đã kết nối lịch live{f' “{title}”' if title else ''}, đang chờ shop lên sóng..."
        base = f"👁️ Đã vào phòng live{f' “{title}”' if title else ''}, đang theo dõi giỏ live"
        return f"{base} (đang ghim: {pinned})" if pinned else base
    if (node, reason_code) == ("listener", "LISTENER_CONNECTED"):
        return "🎧 Đã bật nghe trực tiếp giọng người bán trên phòng live"
    if (node, reason_code) in (("listener", "MEDIA_TOKEN_ERROR"), ("listener", "LISTENER_DISCONNECTED")):
        return "⚠️ Chưa nghe được âm thanh phòng live, đang tự động thử nối lại..."
    if (node, reason_code) == ("listener", "LISTEN_CAP_REACHED"):
        return "⏱️ Đã hết thời lượng nghe tối đa cho phiên này"
    if (node, reason_code) == ("perceive", "LIVE_PRODUCT_CHANGED"):
        pinned = data.get("pinned_name")
        return f"📌 Giỏ live vừa cập nhật (shop đang ghim: {pinned})" if pinned else "📌 Giỏ live vừa cập nhật giá/tồn/món ghim"
    if (node, reason_code) == ("gateway", "ASK_SELLER_SENT") and data.get("text"):
        return f"💬 Đã bình luận hỏi shop: “{data['text']}” — đang nghe và chờ shop trả lời..."
    if (node, reason_code) == ("perceive", "SPEECH_FACTS_EXTRACTED") and quote:
        if data.get("answered_question"):
            return f"✅ Shop đã trả lời! Nghe người bán nói: “{quote}”"
        return f"🎙️ Nghe người bán nói: “{quote}” (đã cập nhật thông số)"
    if (node, reason_code) == ("perceive", "SPEECH_APPROX_OBSERVED") and quote:
        return f"🎙️ Nghe người bán nói ước lượng: “{quote}”"
    if (node, reason_code) in (("perceive", "SPEECH_NO_FACTS"), ("perceive", "SPEECH_UNRESOLVED")) and quote:
        return f"🎙️ Đang nghe live — người bán nói: “{quote}”"
    if (node, reason_code) == ("perceive", "TIMER_QUESTION_TIMEOUT"):
        return "⏰ Hết thời gian chờ shop trả lời câu hỏi, Agent tiếp tục theo dõi live"
    if reason_code in (
        "LIVE_VOUCHER_STARTED",
        "LIVE_STARTED",
        "LIVE_ENDED",
        "ORDER_REJECTED",
        "CONFIRM_TOTAL_CHANGED",
        "USER_STOPPED",
        "TASK_DEADLINE",
        "GRANT_REVOKED",
    ):
        return describe(node, reason_code, evidence, data)
    return None


def register_chat_routes(
    app: FastAPI,
    *,
    db: Database,
    runtime: Any,
    cipher: Fernet,
    client_for: Callable[[Grant], Any],
    orchestrator: ChatOrchestrator | None = None,
) -> None:
    orch = orchestrator or ChatOrchestrator(db, runtime)

    def _extract_raw_token(request: Request, query_token: str | None = None) -> str:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            tok = auth[7:].strip()
            if tok:
                return tok
        if query_token:
            return query_token.strip()
        return request.cookies.get("session", "")

    async def resolve_grant(request: Request, token: str | None = Query(default=None)) -> Grant:
        raw = _extract_raw_token(request, token)
        try:
            grant_id = cipher.decrypt(raw.encode(), ttl=SESSION_SECONDS).decode()
        except InvalidToken:
            raise ApiError(401, "NOT_CONNECTED", "Chưa kết nối tài khoản nền tảng") from None
        async with db.session() as s:
            grant = await s.get(Grant, grant_id)
        if grant is None:
            raise ApiError(401, "NOT_CONNECTED", "Phiên kết nối đã hết hạn")
        exp = grant.expires_at if grant.expires_at.tzinfo else grant.expires_at.replace(tzinfo=UTC)
        if exp <= datetime.now(UTC):
            raise ApiError(401, "NOT_CONNECTED", "Phiên kết nối đã hết hạn")
        return grant

    # ---- Auth status ----------------------------------------------------

    @app.get("/api/v1/auth/status", tags=["livehunt-chat"])
    async def auth_status(request: Request, token: str | None = Query(default=None)):
        raw = _extract_raw_token(request, token)
        if not raw:
            return {"connected": False, "connectUrl": "/api/connect/start?mode=popup"}
        try:
            grant = await resolve_grant(request, token)
        except ApiError:
            return {"connected": False, "connectUrl": "/api/connect/start?mode=popup"}

        client = client_for(grant)
        has_address: bool | None = None
        try:
            has_address = bool((await client.get_default_address()).get("hasDefault"))
        except PlatformError as err:
            if err.status == 401:
                return {"connected": False, "connectUrl": "/api/connect/start?mode=popup"}
        finally:
            await client.aclose()

        return {
            "connected": True,
            "accountId": grant.account_id,
            "scopes": grant.scopes,
            "limits": grant.limits,
            "expiresAt": grant.expires_at.isoformat(),
            "hasDefaultAddress": has_address,
            "connectUrl": "/api/connect/start?mode=popup",
        }

    # ---- Preferences & KOL/KOC Personalization -------------------------

    @app.get("/api/v1/me/preferences", tags=["livehunt-chat"])
    async def get_preferences(grant: Grant = Depends(resolve_grant)):
        prefs = await orch.get_preferences(grant.account_id)
        return prefs.model_dump(mode="json", by_alias=True)

    @app.post("/api/v1/me/favorites", tags=["livehunt-chat"])
    async def toggle_favorite(body: FavoriteBody, grant: Grant = Depends(resolve_grant)):
        fav = FavoriteCreator(
            creator_id=body.creator_id,
            kind="shop" if body.kind == "shop" else "host",
            name=body.name,
            shop_id=body.shop_id,
            shop_name=body.shop_name,
        )
        added, prefs = await orch.toggle_favorite_creator(grant.account_id, fav)
        return {"added": added, "preferences": prefs.model_dump(mode="json", by_alias=True)}

    @app.delete("/api/v1/me/favorites/{creator_id}", tags=["livehunt-chat"])
    async def delete_favorite(creator_id: str, grant: Grant = Depends(resolve_grant)):
        prefs = await orch.remove_favorite_creator(grant.account_id, creator_id)
        return {"removed": True, "preferences": prefs.model_dump(mode="json", by_alias=True)}

    # ---- Discovery endpoints for Widget Drawer & Headless SDK ----------

    @app.get("/api/v1/discovery/lives", tags=["livehunt-chat"])
    async def discovery_lives(
        status: str = "live,scheduled",
        q: str | None = None,
        favorite_only: bool = Query(default=False, alias="favoriteOnly"),
        grant: Grant = Depends(resolve_grant),
    ):
        prefs = await orch.get_preferences(grant.account_id)
        client = client_for(grant)
        try:
            lives = await client.list_lives(status=status, q=q, limit=25)
        finally:
            await client.aclose()
        ranked = rank_lives(lives, prefs.favorite_creators, query=q, favorite_only=favorite_only)
        return {
            "lives": [
                {
                    **r.live.model_dump(mode="json", by_alias=True),
                    "isFavoriteCreator": r.is_favorite_creator,
                    "reasons": r.match_reasons,
                }
                for r in ranked
            ]
        }

    @app.get("/api/v1/discovery/creators", tags=["livehunt-chat"])
    async def discovery_creators(q: str | None = None, grant: Grant = Depends(resolve_grant)):
        prefs = await orch.get_preferences(grant.account_id)
        client = client_for(grant)
        try:
            creators = await client.list_creators(q=q, limit=25)
        finally:
            await client.aclose()
        ranked = rank_creators(creators, prefs.favorite_creators, query=q)
        return {
            "creators": [
                {**c.model_dump(mode="json", by_alias=True), "isFavorite": is_fav}
                for c, is_fav in ranked
            ]
        }

    # ---- Active Task Control (direct stop, independent of chat turn lock) -

    @app.get("/api/v1/tasks/active", tags=["livehunt-chat"])
    async def get_active_task(grant: Grant = Depends(resolve_grant)):
        tid = await orch.resolve_active_task_id(grant.account_id)
        active = await orch._active_task_summary(tid)
        return {"activeTask": active}

    @app.post("/api/v1/tasks/{task_id}/stop", tags=["livehunt-chat"])
    async def stop_task_direct(
        task_id: str,
        body: StopTaskBody | None = None,
        grant: Grant = Depends(resolve_grant),
    ):
        sid = body.session_id if body else None
        if sid:
            async with db.session() as s:
                sess = await s.get(ChatSession, sid)
            if sess is None or sess.account_id != grant.account_id:
                sid = None
        stopped, tid, msg = await orch.stop_running_task(grant.account_id, task_id=task_id, session_id=sid)
        remaining_tid = await orch.resolve_active_task_id(grant.account_id)
        return {
            "stopped": stopped,
            "taskId": tid or task_id,
            "activeTask": await orch._active_task_summary(remaining_tid),
            "message": msg,
        }

    # ---- Conversational Chat Sessions ----------------------------------

    @app.post("/api/v1/chat/sessions", tags=["livehunt-chat"])
    async def create_or_resume_session(body: CreateSessionBody, grant: Grant = Depends(resolve_grant)):
        client = client_for(grant)
        try:
            session_row, messages = await orch.get_or_create_session(
                grant,
                client,
                context=body.context,
                session_id=body.session_id,
            )
        finally:
            await client.aclose()
        active_tid = await orch.resolve_active_task_id(grant.account_id, session_row.active_task_id)
        active_task = await orch._active_task_summary(active_tid)
        prefs = await orch.get_preferences(grant.account_id)
        return {
            "sessionId": session_row.session_id,
            "context": session_row.context or {},
            "draft": session_row.draft or {},
            "activeTask": active_task,
            "favoriteCount": len(prefs.favorite_creators),
            "messages": messages,
        }

    @app.get("/api/v1/chat/sessions/{session_id}/messages", tags=["livehunt-chat"])
    async def get_messages(
        session_id: str,
        after_id: int = Query(default=0, alias="afterId"),
        grant: Grant = Depends(resolve_grant),
    ):
        async with db.session() as s:
            session_row = await s.get(ChatSession, session_id)
        if session_row is None or session_row.account_id != grant.account_id:
            raise ApiError(404, "SESSION_NOT_FOUND", "Không tìm thấy phiên hội thoại")
        msgs = await orch.list_messages(session_id, after_id=after_id)
        active_tid = await orch.resolve_active_task_id(grant.account_id, session_row.active_task_id)
        active_task = await orch._active_task_summary(active_tid)
        return {"sessionId": session_id, "messages": msgs, "activeTask": active_task}

    @app.post("/api/v1/chat/sessions/{session_id}/messages", tags=["livehunt-chat"])
    async def send_message(session_id: str, body: SendMessageBody, grant: Grant = Depends(resolve_grant)):
        client = client_for(grant)
        try:
            result = await orch.handle_turn(
                session_id,
                grant,
                client,
                text=body.text,
                action=body.action.model_dump() if body.action else None,
                context=body.context,
            )
        finally:
            await client.aclose()
        return result

    @app.get("/api/v1/chat/sessions/{session_id}/stream", tags=["livehunt-chat"])
    async def stream_session(
        session_id: str,
        request: Request,
        after_id: int = Query(default=0, alias="afterId"),
        grant: Grant = Depends(resolve_grant),
    ):
        async with db.session() as s:
            session_row = await s.get(ChatSession, session_id)
        if session_row is None or session_row.account_id != grant.account_id:
            raise ApiError(404, "SESSION_NOT_FOUND", "Không tìm thấy phiên hội thoại")

        async def event_stream():
            last_msg_id = after_id
            last_trace_id = 0
            last_trace_text: str | None = None
            last_task_id: str | None = None
            emitted_keys: set[str] = set()
            last_status_sent: str | None = None

            while not await request.is_disconnected():
                async with db.session() as s:
                    sess = await s.get(ChatSession, session_id)
                if sess is None:
                    return

                # 1. Flush any new persisted chat messages
                new_msgs = await orch.list_messages(session_id, after_id=last_msg_id)
                for m in new_msgs:
                    last_msg_id = m["id"]
                    yield f"event: message\ndata: {json.dumps(m, ensure_ascii=False)}\n\n"

                # 2. Mirror active hunting task updates (traces + interactive prompts/cards + live telemetry)
                task_id = sess.active_task_id or await orch.resolve_active_task_id(grant.account_id)
                if task_id != last_task_id:
                    if last_task_id is not None and task_id is None:
                        yield f"event: task_status\ndata: {json.dumps({'taskId': last_task_id, 'status': 'ENDED'}, ensure_ascii=False)}\n\n"
                    last_task_id = task_id
                    last_trace_id = 0
                    last_trace_text = None
                    last_status_sent = None

                if task_id:
                    async with db.session() as s:
                        task_row = await s.get(Task, task_id)
                        traces = (
                            await s.scalars(
                                select(Trace)
                                .where(Trace.task_id == task_id, Trace.id > last_trace_id)
                                .order_by(Trace.id)
                            )
                        ).all()

                    for row in traces:
                        last_trace_id = row.id
                        sentence = format_chat_trace(row.node, row.reason_code, row.evidence or [], row.data or {})
                        if sentence is None or sentence == last_trace_text:
                            continue
                        last_trace_text = sentence
                        saved = await orch.append_message(session_id, "event", sentence, task_id=task_id)
                        last_msg_id = max(last_msg_id, saved["id"])
                        yield f"event: message\ndata: {json.dumps(saved, ensure_ascii=False)}\n\n"

                    state = await runtime.get_state(task_id)
                    if state and task_row is not None:
                        status_sig = json.dumps(
                            {
                                "taskId": task_id,
                                "status": state.get("status"),
                                "candidate": state.get("candidate"),
                                "live_activity": state.get("live_activity"),
                            },
                            sort_keys=True,
                            default=str,
                        )
                        if status_sig != last_status_sent:
                            last_status_sent = status_sig
                            yield f"event: task_status\ndata: {json.dumps({'taskId': task_id, **state}, ensure_ascii=False)}\n\n"

                        rich = build_worker_state_message(task_row.task, state)
                        if rich and rich["dedup_key"] not in emitted_keys:
                            emitted_keys.add(rich["dedup_key"])
                            saved = await orch.append_message(
                                session_id,
                                "assistant",
                                rich["text"],
                                cards=rich["cards"],
                                actions=rich["actions"],
                                task_id=task_id,
                            )
                            last_msg_id = max(last_msg_id, saved["id"])
                            yield f"event: message\ndata: {json.dumps(saved, ensure_ascii=False)}\n\n"

                        if state.get("status") in FINISHED and task_row.status != state.get("status"):
                            async with db.session.begin() as s:
                                tr = await s.get(Task, task_id)
                                if tr is not None:
                                    tr.status = str(state["status"])
                                cs = await s.get(ChatSession, session_id)
                                if cs is not None and cs.active_task_id == task_id:
                                    cs.active_task_id = None

                yield ": keep-alive\n\n"
                await asyncio.sleep(1.0)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
