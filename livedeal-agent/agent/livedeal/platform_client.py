"""The only door from the Agent to the platform: /agent-api/v1 (spec 6.4, 6.5, contract v1.2.0)."""
import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable

import httpx
from httpx_sse import aconnect_sse
from pydantic import ValidationError

from livedeal.models import (
    CartItem,
    CategorySummary,
    Creator,
    Event,
    GrantInfo,
    Live,
    MediaToken,
    Order,
    Quote,
    ResolvedLink,
    Snapshot,
    Voucher,
)

log = logging.getLogger(__name__)

RETRY_DELAYS = (0.5, 1.0, 2.0)
FINAL_EVENTS = {"LIVE_ENDED", "GRANT_REVOKED"}
STREAM_TIMEOUT = httpx.Timeout(10.0, read=45.0)  # the server pings every 15 s
CATEGORY_CACHE_TTL_S = 300.0
_CATEGORY_CACHE: dict[str, tuple[float, int, list[CategorySummary]]] = {}


class PlatformError(Exception):
    def __init__(self, code: str, status: int, data: dict | None = None):
        super().__init__(f"{code} ({status})")
        self.code, self.status = code, status
        self.data = data if isinstance(data, dict) else ({"detail": data} if data is not None else {})


def _unwrap(response: httpx.Response):
    try:
        body = response.json()
        success, data = body["success"], body.get("data")
        code = (body.get("error") or {}).get("code")
    except (ValueError, KeyError, TypeError, AttributeError):
        success, data, code = False, None, None
    if success and response.is_success:
        return data
    raise PlatformError(code or f"HTTP_{response.status_code}", response.status_code, data)


class AgentApiClient:
    def __init__(self, base_url: str, client_id: str, grant_token: str, sleep=asyncio.sleep):
        self._sleep = sleep
        self._http = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/agent-api/v1",
            headers={"X-Agent-Client": client_id, "Authorization": f"Bearer {grant_token}"},
            timeout=15.0,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    @staticmethod
    async def exchange_code(base_url: str, client_id: str, client_secret: str, code: str,
                            *, previous_token: str | None = None) -> GrantInfo:
        headers = {"X-Agent-Client": client_id}
        if previous_token is not None:
            headers["Authorization"] = f"Bearer {previous_token}"
        async with httpx.AsyncClient(timeout=15.0) as http:
            response = await http.post(
                f"{base_url.rstrip('/')}/agent-api/v1/grants/exchange",
                headers=headers,
                json={"code": code, "clientSecret": client_secret},
            )
        return GrantInfo.model_validate(_unwrap(response))

    async def _request(self, method: str, path: str, *, idem_key: str | None = None, retry: bool = True, **kwargs):
        # Idempotency-Key is sent only on side-effecting POST/DELETE endpoints per contract v1.2.0.
        headers = {"Idempotency-Key": idem_key} if idem_key is not None else None
        for delay in (*(RETRY_DELAYS if retry else ()), None):
            try:
                response = await self._http.request(method, path, headers=headers, **kwargs)
            except httpx.TransportError as e:
                if delay is None:
                    raise PlatformError("NETWORK_ERROR", 0) from e
            else:
                if response.status_code < 500 or delay is None:
                    return _unwrap(response)
            await self._sleep(delay)

    async def get_me(self) -> dict:
        return await self._request("GET", "/me")

    async def resolve_link(self, url: str) -> ResolvedLink:
        return ResolvedLink.model_validate(await self._request("POST", "/links/resolve", json={"url": url}))

    async def list_lives(
        self,
        *,
        status: str = "live,scheduled",
        shop_id: str | None = None,
        host_id: str | None = None,
        q: str | None = None,
        limit: int = 20,
    ) -> list[Live]:
        params: dict[str, str | int] = {"status": status, "limit": limit}
        if shop_id:
            params["shopId"] = shop_id
        if host_id:
            params["hostId"] = host_id
        if q:
            params["q"] = q
        data = await self._request("GET", "/lives", params=params)
        return [Live.model_validate(item) for item in data["lives"]]

    async def list_creators(self, *, q: str | None = None, limit: int = 20) -> list[Creator]:
        params: dict[str, str | int] = {"limit": limit}
        if q:
            params["q"] = q
        data = await self._request("GET", "/creators", params=params)
        return [Creator.model_validate(item) for item in data["creators"]]

    async def list_categories(
        self,
        *,
        q: str | None = None,
        limit: int = 100,
        use_cache: bool = True,
    ) -> list[CategorySummary]:
        """Fetches real product categories from platform DB via GET /agent-api/v1/categories with TTL cache."""
        cache_key = str(self._http.base_url)
        now = time.monotonic()
        cached: list[CategorySummary] | None = None
        if use_cache and not q:
            entry = _CATEGORY_CACHE.get(cache_key)
            if entry is not None and (now - entry[0]) < CATEGORY_CACHE_TTL_S and entry[1] >= limit:
                cached = entry[2]

        if cached is None:
            fetch_limit = max(limit, 100) if (use_cache and not q) else limit
            params: dict[str, str | int] = {"limit": fetch_limit}
            if q:
                params["q"] = q
            try:
                data = await self._request("GET", "/categories", params=params)
                raw_list = data.get("categories", []) if isinstance(data, dict) else []
                parsed = [CategorySummary.model_validate(item) for item in raw_list]
            except PlatformError as exc:
                if exc.status in (404, 405, 502, 503):
                    log.debug("Platform /categories unavailable (%s); falling back to live cart taxonomy", exc.code)
                    return []
                raise
            if not q:
                _CATEGORY_CACHE[cache_key] = (now, fetch_limit, parsed)
            cached = parsed
        return [c.model_copy(deep=True) for c in cached[:limit]]

    async def get_live(self, live_id: str) -> Live:
        return Live.model_validate(await self._request("GET", f"/lives/{live_id}"))

    async def get_snapshot(self, live_id: str) -> Snapshot:
        return Snapshot.model_validate(await self._request("GET", f"/lives/{live_id}/snapshot"))

    async def get_cart(self, live_id: str) -> list[CartItem]:
        data = await self._request("GET", f"/lives/{live_id}/cart")
        return [CartItem.model_validate(item) for item in data["items"]]

    async def get_product(self, live_id: str, live_product_id: str) -> dict:
        return await self._request("GET", f"/lives/{live_id}/products/{live_product_id}")

    async def get_media_token(self, live_id: str) -> MediaToken:
        return MediaToken.model_validate(await self._request("GET", f"/lives/{live_id}/media-token"))

    async def post_comment(self, live_id: str, text: str, idem_key: str) -> dict:
        return await self._request(
            "POST",
            f"/lives/{live_id}/comments",
            idem_key=idem_key,
            json={"text": text},
        )

    async def get_live_vouchers(self, live_id: str) -> list[Voucher]:
        data = await self._request("GET", f"/lives/{live_id}/vouchers")
        return [Voucher.model_validate(v) for v in data["vouchers"]]

    async def get_my_vouchers(self) -> list[Voucher]:
        data = await self._request("GET", "/me/vouchers")
        return [Voucher.model_validate(v) for v in data["vouchers"]]

    async def claim_voucher(self, voucher_id: str, idem_key: str) -> dict:
        return await self._request("POST", f"/me/vouchers/{voucher_id}/claim", idem_key=idem_key)

    async def get_default_address(self) -> dict:
        return await self._request("GET", "/me/addresses/default")

    async def get_my_cart(self, live_id: str) -> list[dict]:
        data = await self._request("GET", f"/lives/{live_id}/my-cart")
        return data["items"]

    async def add_to_cart(self, live_id: str, live_product_id: str, quantity: int, idem_key: str) -> dict:
        return await self._request(
            "POST",
            f"/lives/{live_id}/my-cart/items",
            idem_key=idem_key,
            json={"liveProductId": live_product_id, "quantity": quantity},
        )

    async def remove_from_cart(self, live_id: str, item_id: str, idem_key: str) -> dict:
        return await self._request(
            "DELETE",
            f"/lives/{live_id}/my-cart/items/{item_id}",
            idem_key=idem_key,
        )

    async def quote(self, live_id: str, items: list[dict], voucher_code: str | None = None) -> Quote:
        data = await self._request(
            "POST",
            f"/lives/{live_id}/quote",
            json={"items": items, "voucherCode": voucher_code},
        )
        return Quote.model_validate(data)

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
        body: dict = {
            "operationId": operation_id,
            "items": items,
            "voucherCode": voucher_code,
            "paymentMethod": payment_method,
            "expectedTotal": expected_total,
        }
        if payment_transaction_id is not None:
            body["paymentTransactionId"] = payment_transaction_id
        data = await self._request(
            "POST",
            f"/lives/{live_id}/orders",
            idem_key=operation_id,
            # Never resend an order blindly: after an unclear answer the graph looks it up first.
            retry=False,
            json=body,
        )
        return self._receipt(data)

    @staticmethod
    def _receipt(data: dict) -> Order:
        try:
            return Order.model_validate(data)
        except ValueError as exc:
            raise PlatformError("ORDER_RECEIPT_UNVERIFIED", 502) from exc

    async def get_order_by_operation(self, operation_id: str) -> Order | None:
        try:
            data = await self._request("GET", f"/orders/by-operation/{operation_id}")
        except PlatformError as e:
            # A proxy's 404 page says nothing about the order.
            if e.status == 404 and e.code == "NOT_FOUND":
                return None
            raise
        return self._receipt(data)

    async def get_order(self, order_id: str) -> Order:
        return Order.model_validate(await self._request("GET", f"/orders/{order_id}"))

    async def cancel_order(
        self,
        order_id: str,
        idem_key: str,
        reason: str = "Người dùng huỷ trên LiveHunt Console",
    ) -> dict:
        return await self._request(
            "POST",
            f"/orders/{order_id}/cancel",
            idem_key=idem_key,
            json={"reason": reason},
        )

    async def stream_events(
        self,
        live_id: str,
        cursor: str | None,
        get_cursor: Callable[[], str | None] | None = None,
    ) -> AsyncIterator[Event]:
        """Yields events until the live ends or the grant is revoked, resuming after drops.

        On reconnect, prefers get_cursor() (last checkpoint-committed cursor) when provided so
        queued-but-unprocessed events are never skipped; otherwise uses the last live event cursor.
        Grant-private events (cursor=None) never advance the live cursor.
        HTTP 410 CURSOR_EXPIRED raises PlatformError so the runtime takes a fresh snapshot.
        """
        current_cursor = cursor
        failures = 0
        while True:
            active_cursor = get_cursor() if get_cursor is not None else current_cursor
            if active_cursor is None:
                active_cursor = current_cursor
            params = {"cursor": active_cursor} if active_cursor is not None else {}
            try:
                async with aconnect_sse(
                    self._http,
                    "GET",
                    f"/lives/{live_id}/events",
                    params=params,
                    timeout=STREAM_TIMEOUT,
                ) as source:
                    status = source.response.status_code
                    if 400 <= status < 500 and status not in (408, 429):
                        await source.response.aread()
                        _unwrap(source.response)
                    if status == 200:
                        async for message in source.aiter_sse():
                            try:
                                event = Event.model_validate_json(message.data)
                            except ValidationError:
                                log.warning("skipping malformed event on live %s", live_id)
                                continue
                            failures = 0
                            if event.cursor is not None:
                                current_cursor = event.cursor
                            yield event
                            if event.type in FINAL_EVENTS:
                                return
            except httpx.TransportError as e:
                log.info("event stream for live %s dropped: %s", live_id, e)
            await self._sleep(RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)])
            failures += 1
