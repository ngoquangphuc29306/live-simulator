import httpx
import pytest

from livedeal.platform_client import AgentApiClient, PlatformError
from tests.fakes import err, event, ok, sse

BASE = "http://platform.test"
API = f"{BASE}/agent-api/v1"
ORDER = {
    "orderId": "o1",
    "orderCode": "SC-20261127-0001",
    "operationId": "order:t1:1",
    "status": "Pending",
    "total": 1410000,
    "createdAt": "2026-11-27T09:17:30Z",
}


async def no_sleep(_):
    pass


def client():
    return AgentApiClient(BASE, "livedeal", "tok", sleep=no_sleep)


async def place(c):
    return await c.place_order("L1", {"items": [], "paymentMethod": "COD"}, "order:t1:p1:v1")


async def test_retry_keeps_same_idempotency_key(respx_mock):
    route = respx_mock.post(f"{API}/lives/L1/orders").mock(
        side_effect=[httpx.ConnectError("down"), httpx.Response(502, text="bad gateway"), ok(ORDER)])
    order = await place(client())
    assert order.order_id == "o1" and order.total == 1410000
    assert [call.request.headers["Idempotency-Key"] for call in route.calls] == ["order:t1:p1:v1"] * 3


async def test_gives_up_after_three_retries(respx_mock):
    route = respx_mock.post(f"{API}/lives/L1/orders").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(PlatformError) as e:
        await place(client())
    assert e.value.code == "NETWORK_ERROR" and route.call_count == 4


async def test_409_maps_to_price_changed(respx_mock):
    route = respx_mock.post(f"{API}/lives/L1/orders").mock(
        return_value=err(409, "PRICE_CHANGED", {"total": 1700000}))
    with pytest.raises(PlatformError) as e:
        await place(client())
    assert (e.value.code, e.value.status, e.value.data) == ("PRICE_CHANGED", 409, {"total": 1700000})
    assert route.call_count == 1


async def test_sends_credentials_and_a_key_on_posts_without_one(respx_mock):
    route = respx_mock.post(f"{API}/lives/L1/quote").mock(return_value=ok({
        "subtotal": 1590000, "discount": 200000, "shippingFee": 20000, "total": 1410000,
        "voucherApplied": "LIVE200K", "reasons": [], "priceVersion": "p1:3",
        "expiresAt": "2026-12-01T10:05:00Z"}))
    quote = await client().quote("L1", [{"liveProductId": "p1", "quantity": 1}], "LIVE200K")
    headers = route.calls.last.request.headers
    assert quote.total == 1410000
    assert headers["X-Agent-Client"] == "livedeal" and headers["Authorization"] == "Bearer tok"
    assert headers["Idempotency-Key"]


async def test_cart_is_parsed(respx_mock):
    respx_mock.get(f"{API}/lives/L1/cart").mock(return_value=ok({"items": [{
        "liveProductId": "p1", "productId": "af", "name": "AF-500", "attributes": {}, "price": 1590000,
        "originalPrice": 1790000, "stock": 5, "isPinned": True, "version": 2}]}))
    [item] = await client().get_cart("L1")
    assert item.is_pinned and item.price == 1590000


async def test_stream_reconnects_with_last_seq(respx_mock):
    route = respx_mock.get(f"{API}/lives/L1/events").mock(side_effect=[
        sse(event(1), event(2), prefix=": ping\n\n"),
        httpx.ConnectError("dropped"),
        sse(event(3, "LIVE_ENDED")),
    ])
    seen = [e.seq async for e in client().stream_events("L1", None)]
    assert seen == [1, 2, 3]
    assert "cursor" not in route.calls[0].request.url.params
    assert route.calls[2].request.url.params["cursor"] == "2"


async def test_stream_stops_when_grant_is_revoked_on_connect(respx_mock):
    respx_mock.get(f"{API}/lives/L1/events").mock(return_value=err(401, "GRANT_REVOKED"))
    with pytest.raises(PlatformError) as e:
        async for _ in client().stream_events("L1", 7):
            pass
    assert e.value.code == "GRANT_REVOKED"


async def test_stream_skips_a_broken_envelope(respx_mock):
    respx_mock.get(f"{API}/lives/L1/events").mock(
        return_value=sse({"seq": "nonsense"}, event(5, "LIVE_ENDED")))
    assert [e.seq async for e in client().stream_events("L1", None)] == [5]


async def test_exchange_code(respx_mock):
    route = respx_mock.post(f"{API}/grants/exchange").mock(return_value=ok({
        "grantToken": "g", "accountId": "a1", "scopes": ["live.read"],
        "limits": {"maxOrderTotalVnd": 2000000}, "expiresAt": "2026-12-04T00:00:00Z"}))
    info = await AgentApiClient.exchange_code(BASE, "livedeal", "secret", "code-1")
    assert info.grant_token == "g" and info.scopes == ["live.read"]
    assert route.calls.last.request.headers["X-Agent-Client"] == "livedeal"


async def test_stream_waits_and_retries_when_rate_limited(respx_mock):
    respx_mock.get(f"{API}/lives/L1/events").mock(side_effect=[
        err(429, "RATE_LIMITED"), httpx.Response(408), sse(event(9, "LIVE_ENDED"))])
    assert [e.seq async for e in client().stream_events("L1", 8)] == [9]
