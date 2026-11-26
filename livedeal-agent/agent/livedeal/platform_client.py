"""The only door from the Agent to the platform: /agent-api/v1 (spec 6.4, 6.5)."""
import asyncio
import logging
import uuid
from collections.abc import AsyncIterator

import httpx
from httpx_sse import aconnect_sse
from pydantic import ValidationError

from livedeal.models import CartItem, Event, GrantInfo, Order, Quote, ResolvedLink

log = logging.getLogger(__name__)

RETRY_DELAYS = (0.5, 1.0, 2.0)
FINAL_EVENTS = {"LIVE_ENDED", "GRANT_REVOKED"}
STREAM_TIMEOUT = httpx.Timeout(10.0, read=45.0)  # the server pings every 15 s


class PlatformError(Exception):
    def __init__(self, code: str, status: int, data: dict | None = None):
        super().__init__(f"{code} ({status})")
        self.code, self.status, self.data = code, status, data or {}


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
    async def exchange_code(base_url: str, client_id: str, client_secret: str, code: str) -> GrantInfo:
        async with httpx.AsyncClient(timeout=15.0) as http:
            response = await http.post(
                f"{base_url.rstrip('/')}/agent-api/v1/grants/exchange",
                headers={"X-Agent-Client": client_id, "Idempotency-Key": str(uuid.uuid4())},
                json={"code": code, "clientSecret": client_secret},
            )
        return GrantInfo.model_validate(_unwrap(response))

    async def _request(self, method: str, path: str, *, idem_key: str | None = None, **kwargs):
        # The platform requires a key on every POST/DELETE; the same one is reused across retries.
        headers = {"Idempotency-Key": idem_key or str(uuid.uuid4())} if method != "GET" else None
        for delay in (*RETRY_DELAYS, None):
            try:
                response = await self._http.request(method, path, headers=headers, **kwargs)
            except httpx.TransportError as e:
                if delay is None:
                    raise PlatformError("NETWORK_ERROR", 0) from e
            else:
                if response.status_code < 500 or delay is None:
                    return _unwrap(response)
            await self._sleep(delay)

    async def resolve_link(self, url: str) -> ResolvedLink:
        return ResolvedLink.model_validate(await self._request("POST", "/links/resolve", json={"url": url}))

    async def get_live(self, live_id: str) -> dict:
        return await self._request("GET", f"/lives/{live_id}")

    async def get_cart(self, live_id: str) -> list[CartItem]:
        data = await self._request("GET", f"/lives/{live_id}/cart")
        return [CartItem.model_validate(item) for item in data["items"]]

    async def get_product(self, live_id: str, live_product_id: str) -> dict:
        return await self._request("GET", f"/lives/{live_id}/products/{live_product_id}")

    async def get_chat(self, live_id: str, after: str | None = None):
        return await self._request("GET", f"/lives/{live_id}/chat", params={"after": after} if after else None)

    async def post_comment(self, live_id: str, text: str, reply_to: str | None, idem_key: str):
        return await self._request("POST", f"/lives/{live_id}/comments", idem_key=idem_key,
                                   json={"text": text, "replyToMessageId": reply_to})

    async def get_live_vouchers(self, live_id: str):
        return await self._request("GET", f"/lives/{live_id}/vouchers")

    async def get_my_vouchers(self):
        return await self._request("GET", "/me/vouchers")

    async def claim_voucher(self, voucher_id: str, idem_key: str):
        return await self._request("POST", f"/me/vouchers/{voucher_id}/claim", idem_key=idem_key)

    async def get_default_address(self) -> dict:
        return await self._request("GET", "/me/addresses/default")

    async def add_to_cart(self, live_id: str, live_product_id: str, qty: int, expected_price: int,
                          expected_version: int, idem_key: str):
        return await self._request(
            "POST", f"/lives/{live_id}/my-cart/items", idem_key=idem_key,
            json={"liveProductId": live_product_id, "quantity": qty,
                  "expectedPrice": expected_price, "expectedVersion": expected_version})

    async def remove_from_cart(self, live_id: str, item_id: str, idem_key: str):
        return await self._request("DELETE", f"/lives/{live_id}/my-cart/items/{item_id}", idem_key=idem_key)

    async def quote(self, live_id: str, items: list[dict], voucher_code: str | None = None) -> Quote:
        data = await self._request("POST", f"/lives/{live_id}/quote",
                                   json={"items": items, "voucherCode": voucher_code})
        return Quote.model_validate(data)

    async def place_order(self, live_id: str, req: dict, idem_key: str) -> Order:
        data = await self._request("POST", f"/lives/{live_id}/orders", idem_key=idem_key, json=req)
        return Order.model_validate(data)

    async def get_order(self, order_id: str) -> Order:
        return Order.model_validate(await self._request("GET", f"/orders/{order_id}"))

    async def cancel_order(self, order_id: str, idem_key: str):
        return await self._request("POST", f"/orders/{order_id}/cancel", idem_key=idem_key)

    async def stream_events(self, live_id: str, cursor: int | None) -> AsyncIterator[Event]:
        """Yields events until the live ends or the grant is revoked, resuming after drops.

        Duplicates are not filtered here: the runtime dedupes by event_id.
        """
        failures = 0
        while True:
            params = {"cursor": cursor} if cursor is not None else {}
            try:
                async with aconnect_sse(self._http, "GET", f"/lives/{live_id}/events",
                                        params=params, timeout=STREAM_TIMEOUT) as source:
                    status = source.response.status_code
                    if 400 <= status < 500 and status not in (408, 429):  # those two pass with time
                        await source.response.aread()
                        _unwrap(source.response)
                    if status == 200:
                        async for message in source.aiter_sse():
                            try:
                                event = Event.model_validate_json(message.data)
                            except ValidationError:
                                log.warning("skipping malformed event on live %s", live_id)
                                continue
                            failures, cursor = 0, event.seq
                            yield event
                            if event.type in FINAL_EVENTS:
                                return
            except httpx.TransportError as e:
                log.info("event stream for live %s dropped: %s", live_id, e)
            await self._sleep(RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)])
            failures += 1
