"""Builders for Agent API wire responses and an in-memory FakePlatform seeded from contract v1.2.0."""
import asyncio
import copy
import json
import pathlib
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from livedeal.models import (
    CartItem,
    CategorySummary,
    Creator,
    Event,
    Live,
    MediaToken,
    Order,
    Quote,
    QuoteLine,
    ResolvedLink,
    Snapshot,
    Voucher,
)
from livedeal.platform_client import FINAL_EVENTS, PlatformError

CONTRACT_PATH = pathlib.Path(__file__).parents[3] / "docs/contract/agent-api-examples.json"
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
ENDPOINTS = CONTRACT["endpoints"]


def ok(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data, "error": None})


def err(status: int, code: str, data: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json={"success": False, "data": data, "error": {"code": code, "message": code}},
    )


def event(
    seq: int | None,
    type: str = "LIVE_PRODUCT_CHANGED",
    *,
    epoch: str = "e7f3a1",
    live_id: str = "L1",
    entity_version: int | None = None,
    **payload: Any,
) -> dict[str, Any]:
    if seq is None:
        event_id = f"grant:{uuid.uuid4()}"
        cursor = None
    else:
        event_id = f"{live_id}:{epoch}:{seq}"
        cursor = f"{epoch}:{seq}"
    return {
        "schemaVersion": "1",
        "eventId": event_id,
        "seq": seq,
        "cursor": cursor,
        "liveId": live_id,
        "type": type,
        "occurredAt": "2026-11-27T09:05:00Z",
        "entityVersion": entity_version,
        "payload": payload,
    }


def sse(*events: dict[str, Any], prefix: str = "") -> httpx.Response:
    body = prefix + "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


class FakePlatform:
    """In-memory Agent API implementing AgentApiClient's contract for isolated Agent tests."""

    def __init__(
        self,
        *,
        snapshot_data: dict[str, Any] | None = None,
        shipping_fee: int = 20_000,
        now: Callable[[], datetime] | None = None,
    ):
        raw = copy.deepcopy(
            snapshot_data or ENDPOINTS["GET /lives/{liveId}/snapshot"]["response"]["data"]
        )
        snap = Snapshot.model_validate(raw)
        epoch, seq_str = snap.cursor.split(":")
        self.epoch: str = epoch
        self.seq: int = int(seq_str)
        self.live: Live = snap.live
        self.items: dict[str, CartItem] = {i.live_product_id: i for i in snap.items}
        self.extra_lives: list[Live] = []
        self.extra_carts: dict[str, list[CartItem]] = {}
        self.creators: list[Creator] = []
        self.vouchers: dict[str, Voucher] = {v.code: v for v in snap.vouchers}
        self.wallet_vouchers: dict[str, Voucher] = {}
        self.shipping_fee: int = shipping_fee
        self._now: Callable[[], datetime] = now or (lambda: datetime(2026, 11, 27, 9, 15, 40, tzinfo=UTC))

        self.revoked: bool = False
        self.has_default_address: bool = True
        self.allowed_payment_methods: set[str] = {"COD"}
        self.max_order_total_vnd: int = 5_000_000

        # Recorded calls & state
        self.live_events: list[Event] = []
        self._event_queues: list[asyncio.Queue[Event | None]] = []
        self.comments: list[dict[str, Any]] = []
        self._comment_idems: dict[str, dict[str, Any]] = {}
        self.my_cart: dict[str, dict[str, Any]] = {}  # cartItemId -> {cartItemId, liveProductId, quantity}
        self._cart_idems: dict[str, dict[str, Any]] = {}
        self.quote_calls: list[dict[str, Any]] = []
        self.order_requests: list[dict[str, Any]] = []
        self.orders_by_op: dict[str, Order] = {}
        self.orders_by_id: dict[str, Order] = {}
        self.media_token_calls: int = 0
        self.snapshot_calls: int = 0

        # Fault injection hooks for testing recovery paths
        self.order_side_effects: list[Exception | str] = []
        self.comment_side_effects: list[Exception] = []

    def _check_auth(self) -> None:
        if self.revoked:
            raise PlatformError("GRANT_REVOKED", 401)

    @property
    def cursor(self) -> str:
        return f"{self.epoch}:{self.seq}"

    def _next_live_event(self, event_type: str, payload: dict[str, Any], entity_version: int | None = None) -> Event:
        self.seq += 1
        ev = Event(
            schema_version="1",
            event_id=f"{self.live.live_id}:{self.epoch}:{self.seq}",
            seq=self.seq,
            cursor=f"{self.epoch}:{self.seq}",
            live_id=self.live.live_id,
            type=event_type,
            occurred_at=self._now(),
            entity_version=entity_version,
            payload=payload,
        )
        self.live_events.append(ev)
        self._broadcast(ev)
        return ev

    def _emit_grant_event(self, event_type: str, payload: dict[str, Any]) -> Event:
        ev = Event(
            schema_version="1",
            event_id=f"grant:{uuid.uuid4()}",
            seq=None,
            cursor=None,
            live_id=self.live.live_id,
            type=event_type,
            occurred_at=self._now(),
            entity_version=None,
            payload=payload,
        )
        self._broadcast(ev)
        return ev

    def _broadcast(self, ev: Event | None) -> None:
        for q in list(self._event_queues):
            q.put_nowait(ev)

    # --- Seller / environment mutators for tests ---

    def pin(self, live_product_id: str) -> list[Event]:
        emitted: list[Event] = []
        for lp_id, item in list(self.items.items()):
            if item.is_pinned and lp_id != live_product_id:
                updated = item.model_copy(update={"is_pinned": False, "version": item.version + 1})
                self.items[lp_id] = updated
                emitted.append(
                    self._next_live_event(
                        "LIVE_PRODUCT_CHANGED",
                        {"changed": ["isPinned"], "item": updated.model_dump(by_alias=True, mode="json")},
                        entity_version=updated.version,
                    )
                )
        target = self.items[live_product_id]
        if not target.is_pinned:
            updated = target.model_copy(update={"is_pinned": True, "version": target.version + 1})
            self.items[live_product_id] = updated
            emitted.append(
                self._next_live_event(
                    "LIVE_PRODUCT_CHANGED",
                    {"changed": ["isPinned"], "item": updated.model_dump(by_alias=True, mode="json")},
                    entity_version=updated.version,
                )
            )
        return emitted

    def update_item(self, live_product_id: str, **changes: Any) -> Event:
        item = self.items[live_product_id]
        updated = item.model_copy(update={**changes, "version": item.version + 1})
        self.items[live_product_id] = updated
        changed_fields = list(changes.keys())
        return self._next_live_event(
            "LIVE_PRODUCT_CHANGED",
            {"changed": changed_fields, "item": updated.model_dump(by_alias=True, mode="json")},
            entity_version=updated.version,
        )

    def add_item(self, item: CartItem) -> Event:
        self.items[item.live_product_id] = item
        return self._next_live_event(
            "LIVE_PRODUCT_ADDED",
            {"item": item.model_dump(by_alias=True, mode="json")},
            entity_version=item.version,
        )

    def remove_item(self, live_product_id: str) -> Event:
        self.items.pop(live_product_id, None)
        return self._next_live_event("LIVE_PRODUCT_REMOVED", {"liveProductId": live_product_id})

    def start_voucher(self, voucher: Voucher) -> Event:
        self.vouchers[voucher.code] = voucher
        if voucher.target_account_id is not None:
            self.wallet_vouchers[voucher.code] = voucher
            return self._emit_grant_event(
                "LIVE_VOUCHER_STARTED",
                {"voucher": voucher.model_dump(by_alias=True, mode="json")},
            )
        wire = voucher.model_copy(update={"in_wallet": None})
        return self._next_live_event(
            "LIVE_VOUCHER_STARTED",
            {"voucher": wire.model_dump(by_alias=True, mode="json")},
        )

    def end_voucher(self, code: str) -> Event:
        v = self.vouchers.pop(code, None)
        voucher_id = v.voucher_id if v else str(uuid.uuid4())
        return self._next_live_event("LIVE_VOUCHER_ENDED", {"voucherId": voucher_id, "code": code})

    def end_live(self) -> Event:
        ended_at = self._now()
        self.live = self.live.model_copy(update={"status": "ended", "ended_at": ended_at})
        return self._next_live_event("LIVE_ENDED", {"endedAt": ended_at.isoformat().replace("+00:00", "Z")})

    def revoke_grant(self) -> Event:
        self.revoked = True
        return self._emit_grant_event("GRANT_REVOKED", {"grantId": "6f1c2a8e-3d4b-4c55-9a10-2b7e8f9d0a11"})

    def expire_cursor(self, new_epoch: str = "epoch2") -> None:
        self.epoch = new_epoch
        self.seq = 0
        self.live_events.clear()

    def close_streams(self) -> None:
        self._broadcast(None)

    # --- AgentApiClient methods ---

    async def get_me(self) -> dict[str, Any]:
        self._check_auth()
        return copy.deepcopy(ENDPOINTS["GET /me"]["response"]["data"])

    async def aclose(self) -> None:
        pass

    async def resolve_link(self, url: str) -> ResolvedLink:
        self._check_auth()
        if "/store/" in url:
            return ResolvedLink(type="shop", live_id=None, shop_id=self.live.shop_id, status=None)
        return ResolvedLink(type="live", live_id=self.live.live_id, shop_id=self.live.shop_id, status=self.live.status)

    async def list_lives(
        self,
        *,
        status: str = "live,scheduled",
        shop_id: str | None = None,
        host_id: str | None = None,
        q: str | None = None,
        limit: int = 20,
    ) -> list[Live]:
        self._check_auth()
        statuses = {s.strip().lower() for s in status.split(",") if s.strip()}
        all_lives = [self.live, *self.extra_lives]
        out: list[Live] = []
        term = (q or "").strip().lower()
        for lv in all_lives:
            if statuses and lv.status not in statuses:
                continue
            if shop_id and lv.shop_id != shop_id:
                continue
            if host_id and lv.host_id != host_id:
                continue
            if term:
                hay = " ".join([lv.title, lv.shop_name, lv.host_name or "", *lv.tags]).lower()
                if term not in hay:
                    continue
            out.append(lv.model_copy(deep=True))
        return out[:limit]

    async def list_creators(self, *, q: str | None = None, limit: int = 20) -> list[Creator]:
        self._check_auth()
        creators = list(self.creators)
        if not creators:
            all_lives = [self.live, *self.extra_lives]
            by_key: dict[tuple[str, str], Creator] = {}
            for lv in all_lives:
                cid = lv.host_id or lv.shop_id
                kind = "host" if lv.host_id else "shop"
                name = lv.host_name or lv.shop_name
                key = (kind, cid)
                existing = by_key.get(key)
                if existing is None:
                    by_key[key] = Creator(
                        creator_id=cid,
                        kind=kind,
                        name=name,
                        shop_id=lv.shop_id,
                        shop_name=lv.shop_name,
                        avatar_url=lv.thumbnail_url,
                        rating=4.8,
                        active_live_count=1 if lv.status == "live" else 0,
                        upcoming_live_count=1 if lv.status == "scheduled" else 0,
                        tags=list(lv.tags),
                    )
                else:
                    by_key[key] = existing.model_copy(
                        update={
                            "active_live_count": existing.active_live_count + (1 if lv.status == "live" else 0),
                            "upcoming_live_count": existing.upcoming_live_count + (1 if lv.status == "scheduled" else 0),
                            "tags": list(dict.fromkeys([*existing.tags, *lv.tags])),
                        }
                    )
            creators = list(by_key.values())
        term = (q or "").strip().lower()
        if term:
            creators = [
                c for c in creators
                if term in " ".join([c.name, c.shop_name, *c.tags]).lower()
            ]
        return [c.model_copy(deep=True) for c in creators[:limit]]

    async def list_categories(self, *, q: str | None = None, limit: int = 100, use_cache: bool = True) -> list[CategorySummary]:
        del use_cache
        self._check_auth()
        cats = list(getattr(self, "categories", []))
        if not cats:
            seen: set[str] = set()
            for item in self.items.values():
                if item.category and item.category.lower() not in seen:
                    seen.add(item.category.lower())
                    cats.append(CategorySummary(category_id=f"cat-{len(cats)+1}", name=item.category, slug=item.category))
        if q:
            term = q.strip().lower()
            cats = [c for c in cats if term in c.name.lower() or term in c.slug.lower()]
        return [c.model_copy(deep=True) for c in cats[:limit]]

    async def get_live(self, live_id: str) -> Live:
        self._check_auth()
        if live_id == self.live.live_id:
            return self.live.model_copy(deep=True)
        for lv in self.extra_lives:
            if lv.live_id == live_id:
                return lv.model_copy(deep=True)
        raise PlatformError("NOT_FOUND", 404)

    async def get_snapshot(self, live_id: str) -> Snapshot:
        self._check_auth()
        self.snapshot_calls += 1
        lv = await self.get_live(live_id)
        items = self.extra_carts.get(live_id) if live_id != self.live.live_id else list(self.items.values())
        return Snapshot(
            cursor=self.cursor,
            live=lv,
            items=[i.model_copy(deep=True) for i in (items or [])],
            vouchers=[v.model_copy(deep=True) for v in self.vouchers.values()],
        )

    async def get_cart(self, live_id: str) -> list[CartItem]:
        self._check_auth()
        if live_id != self.live.live_id and live_id in self.extra_carts:
            return [i.model_copy(deep=True) for i in self.extra_carts[live_id]]
        return [i.model_copy(deep=True) for i in self.items.values()]

    async def get_product(self, live_id: str, live_product_id: str) -> dict[str, Any]:
        self._check_auth()
        item = self.items.get(live_product_id)
        if item is None:
            raise PlatformError("NOT_FOUND", 404)
        return {
            "liveProductId": item.live_product_id,
            "name": item.name,
            "category": item.category,
            "attributes": dict(item.attributes),
            "description": "",
            "imageUrls": [],
        }

    async def get_media_token(self, live_id: str) -> MediaToken:
        self._check_auth()
        self.media_token_calls += 1
        if self.live.status != "live":
            raise PlatformError("LIVE_NOT_STARTED", 409)
        data = copy.deepcopy(ENDPOINTS["GET /lives/{liveId}/media-token"]["response"]["data"])
        data["token"] = f"tok-{self.media_token_calls}"
        data["expiresAt"] = (self._now() + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        return MediaToken.model_validate(data)

    async def post_comment(self, live_id: str, text: str, idem_key: str) -> dict[str, Any]:
        self._check_auth()
        if self.comment_side_effects:
            raise self.comment_side_effects.pop(0)
        if idem_key in self._comment_idems:
            return self._comment_idems[idem_key]
        res = {
            "commentId": str(uuid.uuid4()),
            "sentAt": self._now().isoformat().replace("+00:00", "Z"),
            "displayName": "🤖 Ngọc Anh (Agent)",
        }
        self._comment_idems[idem_key] = res
        self.comments.append({"live_id": live_id, "text": text, "idem_key": idem_key, **res})
        return res

    async def get_live_vouchers(self, live_id: str) -> list[Voucher]:
        self._check_auth()
        return [v.model_copy(deep=True) for v in self.vouchers.values()]

    async def get_my_vouchers(self) -> list[Voucher]:
        self._check_auth()
        return [v.model_copy(deep=True) for v in self.wallet_vouchers.values()]

    async def claim_voucher(self, voucher_id: str, idem_key: str) -> dict[str, Any]:
        self._check_auth()
        for v in self.vouchers.values():
            if v.voucher_id == voucher_id:
                claimed = v.model_copy(update={"in_wallet": True})
                self.wallet_vouchers[v.code] = claimed
                return {"voucherId": voucher_id, "inWallet": True}
        raise PlatformError("NOT_FOUND", 404)

    async def get_default_address(self) -> dict[str, Any]:
        self._check_auth()
        if not self.has_default_address:
            return {"hasDefault": False, "province": None, "district": None}
        return {"hasDefault": True, "province": "TP. Hồ Chí Minh", "district": "Quận 1"}

    async def get_my_cart(self, live_id: str) -> list[dict[str, Any]]:
        self._check_auth()
        return list(self.my_cart.values())

    async def add_to_cart(self, live_id: str, live_product_id: str, quantity: int, idem_key: str) -> dict[str, Any]:
        self._check_auth()
        if idem_key in self._cart_idems:
            return self._cart_idems[idem_key]
        for existing in self.my_cart.values():
            if existing["liveProductId"] == live_product_id:
                res = {"added": False, "cartItemId": existing["cartItemId"], "quantity": existing["quantity"]}
                self._cart_idems[idem_key] = res
                return res
        cart_item_id = str(uuid.uuid4())
        entry = {"cartItemId": cart_item_id, "liveProductId": live_product_id, "quantity": quantity}
        self.my_cart[cart_item_id] = entry
        res = {"added": True, "cartItemId": cart_item_id, "quantity": quantity}
        self._cart_idems[idem_key] = res
        return res

    async def remove_from_cart(self, live_id: str, item_id: str, idem_key: str) -> dict[str, Any]:
        self._check_auth()
        self.my_cart.pop(item_id, None)
        return {"removed": True}

    def _compute_quote(self, items: list[dict[str, Any]], voucher_code: str | None) -> Quote:
        lines: list[QuoteLine] = []
        subtotal = 0
        for req in items:
            lp_id = req["liveProductId"]
            qty = int(req["quantity"])
            if lp_id not in self.items:
                raise PlatformError("NOT_FOUND", 404)
            ci = self.items[lp_id]
            subtotal += ci.price * qty
            lines.append(
                QuoteLine(
                    live_product_id=lp_id,
                    unit_price=ci.price,
                    quantity=qty,
                    stock=ci.stock,
                    version=ci.version,
                )
            )

        discount = 0
        voucher_applied: str | None = None
        reasons: list[str] = []
        if voucher_code:
            v = self.vouchers.get(voucher_code) or self.wallet_vouchers.get(voucher_code)
            now = self._now()
            if v is None:
                reasons.append("VOUCHER_INVALID:INACTIVE")
            elif now < v.starts_at:
                reasons.append("VOUCHER_INVALID:NOT_STARTED")
            elif now > v.ends_at:
                reasons.append("VOUCHER_INVALID:EXPIRED")
            elif v.remaining <= 0:
                reasons.append("VOUCHER_INVALID:EXHAUSTED")
            elif subtotal < v.min_order_amount:
                reasons.append("VOUCHER_INVALID:MIN_ORDER")
            elif v.livestream_id and v.livestream_id != self.live.live_id:
                reasons.append("VOUCHER_INVALID:WRONG_LIVESTREAM")
            else:
                if v.type == "FixedAmount":
                    discount = v.value
                else:
                    discount = (subtotal * v.value) // 100
                    if v.max_value is not None:
                        discount = min(discount, v.max_value)
                voucher_applied = v.code

        total = max(0, subtotal - discount) + self.shipping_fee
        return Quote(
            subtotal=subtotal,
            discount=discount,
            shipping_fee=self.shipping_fee,
            total=total,
            voucher_applied=voucher_applied,
            reasons=reasons,
            expires_at=self._now() + timedelta(minutes=5),
            lines=lines,
        )

    async def quote(self, live_id: str, items: list[dict], voucher_code: str | None = None) -> Quote:
        self._check_auth()
        self.quote_calls.append({"live_id": live_id, "items": copy.deepcopy(items), "voucher_code": voucher_code})
        return self._compute_quote(items, voucher_code)

    async def place_order(
        self,
        live_id: str,
        operation_id: str,
        items: list[dict],
        voucher_code: str | None,
        payment_method: str,
        expected_total: int,
        payment_transaction_id: str | None = None,
    ) -> Order:
        self._check_auth()
        req = {
            "live_id": live_id,
            "operation_id": operation_id,
            "items": copy.deepcopy(items),
            "voucher_code": voucher_code,
            "payment_method": payment_method,
            "expected_total": expected_total,
            "payment_transaction_id": payment_transaction_id,
        }
        self.order_requests.append(req)

        if self.order_side_effects:
            effect = self.order_side_effects.pop(0)
            if effect == "CREATE_THEN_NETWORK_ERROR":
                # Simulates response lost after server committed the order.
                self._commit_order(operation_id, items, voucher_code, payment_method, expected_total, payment_transaction_id)
                raise PlatformError("NETWORK_ERROR", 0)
            if isinstance(effect, Exception):
                raise effect

        if operation_id in self.orders_by_op:
            return self.orders_by_op[operation_id]

        return self._commit_order(operation_id, items, voucher_code, payment_method, expected_total, payment_transaction_id)

    def _commit_order(
        self,
        operation_id: str,
        items: list[dict],
        voucher_code: str | None,
        payment_method: str,
        expected_total: int,
        payment_transaction_id: str | None = None,
    ) -> Order:
        if payment_method not in self.allowed_payment_methods:
            raise PlatformError("PAYMENT_NOT_ALLOWED", 403)
        if expected_total > self.max_order_total_vnd:
            raise PlatformError("LIMIT_EXCEEDED", 403, {"limit": "maxOrderTotalVnd", "value": self.max_order_total_vnd})
        if not self.has_default_address:
            raise PlatformError("NO_DEFAULT_ADDRESS", 409)
        if self.live.status != "live":
            raise PlatformError("LIVE_ENDED", 409)
        q = self._compute_quote(items, voucher_code)
        if voucher_code and not q.voucher_applied:
            reason = q.reasons[0].split(":", 1)[-1] if q.reasons else "INACTIVE"
            code = "VOUCHER_EXHAUSTED" if reason == "EXHAUSTED" else "VOUCHER_INVALID"
            status = 409 if code == "VOUCHER_EXHAUSTED" else 400
            raise PlatformError(code, status, {"reason": reason})
        if q.total != expected_total:
            raise PlatformError("PRICE_CHANGED", 409, {"quote": q.model_dump(by_alias=True, mode="json")})
        for req_item in items:
            ci = self.items[req_item["liveProductId"]]
            if ci.stock < req_item["quantity"]:
                raise PlatformError("OUT_OF_STOCK", 409)
        for req_item in items:
            ci = self.items[req_item["liveProductId"]]
            self.items[ci.live_product_id] = ci.model_copy(
                update={"stock": ci.stock - req_item["quantity"], "version": ci.version + 1}
            )
        if voucher_code and voucher_code in self.vouchers:
            v = self.vouchers[voucher_code]
            self.vouchers[voucher_code] = v.model_copy(update={"remaining": max(0, v.remaining - 1)})
        is_paid_momo = payment_method == "MoMo" and bool(payment_transaction_id)
        order = Order(
            order_id=str(uuid.uuid4()),
            order_code=f"SC-FAKE-{len(self.orders_by_op) + 1:04d}",
            operation_id=operation_id,
            status="Pending" if (payment_method == "COD" or is_paid_momo) else "Waiting",
            total=q.total,
            payment_method=payment_method,
            payment_status="Paid" if is_paid_momo else "Pending",
            payment_transaction_id=payment_transaction_id if payment_method == "MoMo" else None,
            created_at=self._now(),
        )
        self.orders_by_op[operation_id] = order
        self.orders_by_id[order.order_id] = order
        return order

    async def get_order_by_operation(self, operation_id: str) -> Order | None:
        self._check_auth()
        return self.orders_by_op.get(operation_id)

    async def get_order(self, order_id: str) -> Order:
        self._check_auth()
        if order_id not in self.orders_by_id:
            raise PlatformError("NOT_FOUND", 404)
        return self.orders_by_id[order_id]

    async def cancel_order(self, order_id: str, idem_key: str, reason: str = "") -> dict[str, Any]:
        self._check_auth()
        order = self.orders_by_id.get(order_id)
        if order is None:
            raise PlatformError("NOT_FOUND", 404)
        cancelled = order.model_copy(update={"status": "Cancelled"})
        self.orders_by_id[order_id] = cancelled
        self.orders_by_op[order.operation_id] = cancelled
        return {"orderId": order_id, "status": "Cancelled"}

    async def stream_events(
        self,
        live_id: str,
        cursor: str | None,
        get_cursor: Callable[[], str | None] | None = None,
    ) -> AsyncIterator[Event]:
        self._check_auth()
        active_cursor = get_cursor() if get_cursor is not None else cursor
        if active_cursor is None:
            active_cursor = cursor

        start_seq = 0
        if active_cursor is not None:
            epoch, _, seq_str = active_cursor.partition(":")
            if epoch != self.epoch or not seq_str.isdigit():
                raise PlatformError("CURSOR_EXPIRED", 410)
            start_seq = int(seq_str)

        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self._event_queues.append(queue)
        try:
            for ev in list(self.live_events):
                if ev.seq is not None and ev.seq > start_seq:
                    yield ev
                    if ev.type in FINAL_EVENTS:
                        return
            while True:
                ev = await queue.get()
                if ev is None:
                    return
                yield ev
                if ev.type in FINAL_EVENTS:
                    return
        finally:
            if queue in self._event_queues:
                self._event_queues.remove(queue)


class FakeLlm:
    """Deterministic fake matching LlmGateway.json(...) for unit & integration tests."""

    def __init__(self, responses: dict[str, Any] | Callable[[str, str, str, type], Any] | None = None):
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    async def json(self, prompt_id: str, system: str, user: str, schema: type):
        self.calls.append({"prompt_id": prompt_id, "system": system, "user": user, "schema": schema})
        if self._responses is None:
            return None
        if callable(self._responses):
            raw = self._responses(prompt_id, system, user, schema)
        else:
            entry = self._responses.get(prompt_id)
            if isinstance(entry, list):
                raw = entry.pop(0) if entry else None
            elif callable(entry):
                raw = entry(system, user, schema)
            else:
                raw = entry
        if raw is None:
            return None
        if isinstance(raw, schema):
            return raw
        if isinstance(raw, dict):
            return schema.model_validate(raw)
        return raw
