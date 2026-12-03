"""LiveHunt Public Client API (/api/v1/*) powering both the Embeddable Widget SDK and Headless SDK clients."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from livedeal.chat_orchestrator import ChatOrchestrator, build_payment_outcome_message, build_worker_state_message
from livedeal.console_api import ApiError, FINISHED, NON_CANCELLABLE_ORDER_STATUSES, describe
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


class UpdatePreferencesBody(BaseModel):
    preferred_categories: list[str] | None = Field(default=None, alias="preferredCategories")
    default_max_total_vnd: int | None = Field(default=None, alias="defaultMaxTotalVnd")
    default_close_mode: Literal["auto_order", "confirm_first"] | None = Field(default=None, alias="defaultCloseMode")
    preferred_payment_method: Literal["COD", "MoMo"] | None = Field(default=None, alias="preferredPaymentMethod")
    preferred_specs: dict[str, Any] | None = Field(default=None, alias="preferredSpecs")
    style_notes: list[str] | None = Field(default=None, alias="styleNotes")
    merge: bool = False

    model_config = {"populate_by_name": True}


class StopTaskBody(BaseModel):
    session_id: str | None = Field(default=None, alias="sessionId")

    model_config = {"populate_by_name": True}


class MoMoDemoCompleteBody(BaseModel):
    operation_id: str = Field(alias="operationId")
    outcome: Literal["paid", "failed", "expired", "cancelled"]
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
        "ORDER_SUCCESS",
        "ORDER_PENDING",
        "ORDER_TRANSIENT_ERROR",
        "ORDER_RECONCILED_FOUND",
        "RECONCILE_RESEND",
        "MOMO_PAYMENT_PENDING",
        "MOMO_PAYMENT_PAID",
        "MOMO_PAYMENT_FAILED",
        "MOMO_PAYMENT_EXPIRED",
        "MOMO_PAYMENT_CANCELLED",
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

    def _supported_payment_methods(grant: Grant) -> list[str]:
        fn = getattr(runtime, "supported_payment_methods", None)
        if callable(fn):
            return list(fn(grant.limits))
        raw = (grant.limits or {}).get("allowedPaymentMethods") if isinstance(grant.limits, dict) else None
        if isinstance(raw, list) and "COD" in raw:
            return ["COD"]
        return ["COD"]

    async def _list_confirmed_orders(account_id: str, client: Any = None) -> list[dict[str, Any]]:
        """Returns backend-confirmed orders for this account (deduped by orderId), reconciled with DB & platform status."""
        async with db.session() as s:
            rows = (
                await s.execute(
                    select(Task)
                    .join(Grant, Grant.id == Task.grant_id)
                    .where(Grant.account_id == account_id)
                    .order_by(Task.created_at.desc())
                    .limit(30)
                )
            ).scalars().all()
        seen_ids: set[str] = set()
        orders: list[dict[str, Any]] = []
        get_order_fn = getattr(client, "get_order", None) if client is not None else None
        for row in rows:
            st = await runtime.get_state(row.task_id)
            if not st or not st.get("order"):
                continue
            od = st["order"]
            oid = str(od.get("order_id") or od.get("order_code") or "")
            if not oid or oid in seen_ids:
                continue
            seen_ids.add(oid)
            pm = od.get("payment_method") or "COD"
            ps = od.get("payment_status")
            status = "Cancelled" if row.status == "CANCELLED" else str(od.get("status") or row.status or "Pending")
            real_order_id = od.get("order_id")
            if (
                real_order_id
                and status not in NON_CANCELLABLE_ORDER_STATUSES
                and callable(get_order_fn)
            ):
                try:
                    live_order = await get_order_fn(str(real_order_id))
                    status = str(live_order.status or status)
                    if live_order.payment_status:
                        ps = str(live_order.payment_status)
                    if status == "Cancelled" and row.status != "CANCELLED":
                        async with db.session.begin() as s:
                            tr = await s.get(Task, row.task_id)
                            if tr is not None:
                                tr.status = "CANCELLED"
                except PlatformError as err:
                    if err.status == 404 or err.code == "NOT_FOUND":
                        status = "NotFound"
                except Exception:
                    pass
            created_at = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
            cancellable = status not in NON_CANCELLABLE_ORDER_STATUSES and status != "NotFound"
            orders.append({
                "taskId": row.task_id,
                "liveId": (row.task or {}).get("liveId"),
                "orderId": real_order_id,
                "orderCode": od.get("order_code"),
                "operationId": od.get("operation_id"),
                "total": int(od.get("total") or 0),
                "status": status,
                "cancellable": cancellable,
                "paymentMethod": pm,
                "paymentStatus": ps,
                "paymentTransactionId": od.get("payment_transaction_id"),
                "isDemoPayment": pm == "MoMo",
                "productName": st.get("candidate") or (row.task.get("product") or {}).get("query") or "Sản phẩm",
                "createdAt": created_at.isoformat(),
            })
        return orders

    def _keys_from_message(msg: dict[str, Any]) -> set[str]:
        keys: set[str] = set()
        for card in msg.get("cards") or []:
            ctype = card.get("type")
            if ctype == "confirm_card" and card.get("cardId"):
                keys.add(f"card:{card['cardId']}")
            elif ctype == "order_card":
                oid = card.get("orderId") or card.get("orderCode")
                if oid:
                    keys.add(f"order:{oid}")
            elif ctype == "payment_status_card":
                op_id = card.get("operationId") or ""
                pst = str(card.get("paymentStatus") or "").upper()
                if pst == "PAID" and card.get("orderStatus") == "PENDING":
                    keys.add(f"momo_paid_ordering:{op_id}")
                elif pst == "PENDING":
                    keys.add(f"momo_pending:{op_id}")
                elif pst in ("FAILED", "EXPIRED", "CANCELLED"):
                    keys.add(f"momo_outcome:{op_id}:{pst}")
        return keys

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
            "supportedPaymentMethods": _supported_payment_methods(grant),
            "expiresAt": grant.expires_at.isoformat(),
            "hasDefaultAddress": has_address,
            "connectUrl": "/api/connect/start?mode=popup",
        }

    # ---- Preferences & KOL/KOC Personalization -------------------------

    @app.get("/api/v1/me/preferences", tags=["livehunt-chat"])
    async def get_preferences(grant: Grant = Depends(resolve_grant)):
        prefs = await orch.get_preferences(grant.account_id)
        return prefs.model_dump(mode="json", by_alias=True)

    @app.put("/api/v1/me/preferences", tags=["livehunt-chat"])
    async def put_preferences(body: UpdatePreferencesBody, grant: Grant = Depends(resolve_grant)):
        patch: dict[str, Any] = {}
        fields_set = body.model_fields_set
        if "preferred_categories" in fields_set:
            patch["preferred_categories"] = body.preferred_categories or []
        if "default_max_total_vnd" in fields_set:
            patch["default_max_total_vnd"] = body.default_max_total_vnd
        if "default_close_mode" in fields_set and body.default_close_mode:
            patch["default_close_mode"] = body.default_close_mode
        if "preferred_payment_method" in fields_set and body.preferred_payment_method:
            patch["preferred_payment_method"] = body.preferred_payment_method
        if "preferred_specs" in fields_set:
            patch["preferred_specs"] = body.preferred_specs or {}
        if "style_notes" in fields_set:
            patch["style_notes"] = body.style_notes or []
        updated = await orch.update_preferences(grant.account_id, patch, merge=body.merge)
        return updated.model_dump(mode="json", by_alias=True)

    @app.delete("/api/v1/me/preferences/profile", tags=["livehunt-chat"])
    async def clear_profile_preferences(grant: Grant = Depends(resolve_grant)):
        updated = await orch.reset_profile(grant.account_id)
        return updated.model_dump(mode="json", by_alias=True)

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

    @app.get("/api/v1/me/orders", tags=["livehunt-chat"])
    async def get_my_orders(grant: Grant = Depends(resolve_grant)):
        client = client_for(grant)
        try:
            orders = await _list_confirmed_orders(grant.account_id, client=client)
        finally:
            await client.aclose()
        return {"orders": orders}

    @app.get("/api/v1/me/cart", tags=["livehunt-chat"])
    async def get_my_live_cart(
        live_id: str | None = Query(default=None, alias="liveId"),
        grant: Grant = Depends(resolve_grant),
    ):
        target_live_id = live_id
        if not target_live_id:
            active_tid = await orch.resolve_active_task_id(grant.account_id)
            if active_tid:
                async with db.session() as s:
                    trow = await s.get(Task, active_tid)
                if trow and isinstance(trow.task, dict):
                    target_live_id = trow.task.get("liveId")
        if not target_live_id:
            async with db.session() as s:
                sess = (
                    await s.scalars(
                        select(ChatSession)
                        .where(ChatSession.account_id == grant.account_id)
                        .order_by(ChatSession.updated_at.desc())
                        .limit(1)
                    )
                ).first()
            if sess is not None:
                target_live_id = (sess.draft or {}).get("liveId") or (sess.context or {}).get("liveId")

        has_scope = "cart.write" in (grant.scopes or [])
        if not target_live_id or not has_scope:
            return {
                "liveId": target_live_id,
                "liveTitle": None,
                "hasScope": has_scope,
                "items": [],
                "totalItems": 0,
                "totalAmount": 0,
            }

        client = client_for(grant)
        try:
            raw_items = await client.get_my_cart(target_live_id)
            catalog_by_id: dict[str, Any] = {}
            live_title: str | None = None
            try:
                catalog = await client.get_cart(target_live_id)
                catalog_by_id = {it.live_product_id: it for it in catalog}
            except Exception:
                pass
            try:
                live_info = await client.get_live(target_live_id)
                live_title = live_info.title
            except Exception:
                pass
        except PlatformError as err:
            if err.status in (403, 404):
                return {
                    "liveId": target_live_id,
                    "liveTitle": None,
                    "hasScope": has_scope,
                    "items": [],
                    "totalItems": 0,
                    "totalAmount": 0,
                }
            raise
        finally:
            await client.aclose()

        enriched: list[dict[str, Any]] = []
        total_items = 0
        total_amount = 0
        for row in raw_items or []:
            lp_id = str(row.get("liveProductId") or row.get("live_product_id") or "")
            qty = max(1, int(row.get("quantity") or 1))
            cat = catalog_by_id.get(lp_id)
            unit_price = int(cat.price) if cat is not None else int(row.get("price") or 0)
            orig_price = int(cat.original_price) if cat is not None else unit_price
            line_total = unit_price * qty
            total_items += qty
            total_amount += line_total
            enriched.append({
                "cartItemId": str(row.get("cartItemId") or row.get("id") or lp_id),
                "liveProductId": lp_id,
                "name": cat.name if cat is not None else (row.get("name") or "Sản phẩm trong live"),
                "price": unit_price,
                "originalPrice": orig_price,
                "quantity": qty,
                "stock": int(cat.stock) if cat is not None else None,
                "lineTotal": line_total,
            })
        return {
            "liveId": target_live_id,
            "liveTitle": live_title,
            "hasScope": has_scope,
            "items": enriched,
            "totalItems": total_items,
            "totalAmount": total_amount,
        }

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
        ranked = rank_lives(lives, prefs.favorite_creators, query=q, favorite_only=favorite_only, preferences=prefs)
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

    @app.post("/api/v1/tasks/{task_id}/payment/momo-demo", tags=["livehunt-chat"])
    async def complete_momo_demo(
        task_id: str,
        body: MoMoDemoCompleteBody,
        grant: Grant = Depends(resolve_grant),
    ):
        async with db.session() as s:
            row = (
                await s.execute(
                    select(Task, Grant.account_id)
                    .join(Grant, Grant.id == Task.grant_id)
                    .where(Task.task_id == task_id)
                )
            ).first()
        if row is None or row[0].grant_id != grant.id or "order" not in grant.scopes:
            raise ApiError(404, "TASK_NOT_FOUND", "Không tìm thấy task của tài khoản này")
        task_row = row[0]

        complete_fn = getattr(runtime, "complete_momo_demo_payment", None)
        if not callable(complete_fn):
            raise ApiError(400, "PAYMENT_NOT_ALLOWED", "Backend hiện chưa hỗ trợ thanh toán Ví MoMo")
        res = await complete_fn(task_id, body.operation_id, body.outcome)
        state = res.get("state") or {}

        if state.get("status") in FINISHED and task_row.status != state.get("status"):
            async with db.session.begin() as s:
                tr = await s.get(Task, task_id)
                if tr is not None:
                    tr.status = str(state["status"])
                if body.session_id:
                    cs = await s.get(ChatSession, body.session_id)
                    if cs is not None and cs.account_id == grant.account_id and cs.active_task_id == task_id:
                        cs.active_task_id = None

        saved_msg = None
        if body.session_id:
            async with db.session() as s:
                sess = await s.get(ChatSession, body.session_id)
            if sess is not None and sess.account_id == grant.account_id:
                existing_msgs = await orch.list_messages(body.session_id)
                existing_keys: set[str] = set()
                for m in existing_msgs:
                    existing_keys.update(_keys_from_message(m))

                rich = None
                if state.get("status") == "ORDERED" and state.get("order"):
                    od = state["order"]
                    try:
                        await orch.learn_from_order(
                            grant.account_id,
                            order_id=str(od.get("order_id") or od.get("orderId") or task_id),
                            product_id=str(od.get("product_id") or (task_row.task.get("product") or {}).get("targetProductId") or "") or None,
                            name=str(od.get("product_name") or (task_row.task.get("product") or {}).get("query") or "") or None,
                            category=(task_row.task.get("product") or {}).get("category"),
                            total_vnd=int(od.get("total") or 0),
                            payment_method=str(od.get("payment_method") or "MoMo"),
                            shop_name=od.get("shop_name"),
                        )
                    except Exception:
                        pass
                    rich = build_worker_state_message(task_row.task, state)
                elif state.get("status") == "ORDERING" and state.get("pending_order"):
                    rich = build_worker_state_message(task_row.task, state)
                elif state.get("last_payment_outcome"):
                    rich = build_payment_outcome_message(task_row.task, state["last_payment_outcome"])
                elif res.get("payment"):
                    rich = build_payment_outcome_message(task_row.task, res["payment"])

                if rich is not None and rich["dedup_key"] not in existing_keys:
                    saved_msg = await orch.append_message(
                        body.session_id,
                        "assistant",
                        rich["text"],
                        cards=rich["cards"],
                        actions=rich["actions"],
                        task_id=task_id,
                    )

        active_tid = await orch.resolve_active_task_id(grant.account_id)
        latest_prefs = await orch.get_preferences(grant.account_id)
        return {
            "payment": res.get("payment"),
            "activeTask": await orch._active_task_summary(active_tid),
            "order": state.get("order"),
            "message": saved_msg,
            "orders": await _list_confirmed_orders(grant.account_id),
            "preferences": latest_prefs.model_dump(mode="json", by_alias=True),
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
            orders = await _list_confirmed_orders(grant.account_id, client=client)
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
            "preferences": prefs.model_dump(mode="json", by_alias=True),
            "supportedPaymentMethods": _supported_payment_methods(grant),
            "orders": orders,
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
            for existing_m in await orch.list_messages(session_id):
                emitted_keys.update(_keys_from_message(existing_m))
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
                    emitted_keys.update(_keys_from_message(m))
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
                        if task_row is None or task_row.grant_id != grant.id:
                            return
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
                                "pending_order": state.get("pending_order"),
                                "order": state.get("order"),
                                "last_payment_outcome": state.get("last_payment_outcome"),
                                "live_activity": state.get("live_activity"),
                            },
                            sort_keys=True,
                            default=str,
                        )
                        if status_sig != last_status_sent:
                            last_status_sent = status_sig
                            yield f"event: task_status\ndata: {json.dumps({'taskId': task_id, **state}, ensure_ascii=False)}\n\n"

                        rich_items: list[dict[str, Any]] = []
                        if state.get("last_payment_outcome"):
                            pm_out = build_payment_outcome_message(task_row.task, state["last_payment_outcome"])
                            if pm_out is not None:
                                rich_items.append(pm_out)
                        rich = build_worker_state_message(task_row.task, state)
                        if rich is not None:
                            rich_items.append(rich)

                        for item_msg in rich_items:
                            if item_msg["dedup_key"] not in emitted_keys:
                                emitted_keys.add(item_msg["dedup_key"])
                                saved = await orch.append_message(
                                    session_id,
                                    "assistant",
                                    item_msg["text"],
                                    cards=item_msg["cards"],
                                    actions=item_msg["actions"],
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
