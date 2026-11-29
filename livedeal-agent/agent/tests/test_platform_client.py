import json

import httpx
import pytest

from livedeal.models import Live, MediaToken, Order, Quote, Snapshot, Voucher
from livedeal.platform_client import AgentApiClient, PlatformError
from tests.fakes import CONTRACT, ENDPOINTS, FakePlatform, err, event, ok, sse

BASE = "http://platform.test"
API = f"{BASE}/agent-api/v1"
LIVE_ID = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
ORDER_DATA = ENDPOINTS["POST /lives/{liveId}/orders"]["response"]["data"]
QUOTE_DATA = ENDPOINTS["POST /lives/{liveId}/quote"]["response"]["data"]
SNAPSHOT_DATA = ENDPOINTS["GET /lives/{liveId}/snapshot"]["response"]["data"]
MEDIA_TOKEN_DATA = ENDPOINTS["GET /lives/{liveId}/media-token"]["response"]["data"]


async def no_sleep(_):
    pass


def client():
    return AgentApiClient(BASE, "livedeal", "tok", sleep=no_sleep)


async def place(c, op_id="order:t1:1", expected_total=1410000):
    return await c.place_order(
        LIVE_ID,
        operation_id=op_id,
        items=[{"liveProductId": "a1000000-0000-4000-8000-000000000002", "quantity": 1}],
        voucher_code="LIVE200K",
        payment_method="COD",
        expected_total=expected_total,
    )


def test_get_chat_removed():
    assert not hasattr(AgentApiClient, "get_chat")


async def add(c, key="cart:t1:1"):
    return await c.add_to_cart(LIVE_ID, "a1000000-0000-4000-8000-000000000002", 1, idem_key=key)


async def test_retry_keeps_same_idempotency_key(respx_mock):
    route = respx_mock.post(f"{API}/lives/{LIVE_ID}/my-cart/items").mock(
        side_effect=[httpx.ConnectError("down"), httpx.Response(502, text="bad gateway"), ok({"added": True})]
    )
    assert await add(client()) == {"added": True}
    assert [call.request.headers["Idempotency-Key"] for call in route.calls] == ["cart:t1:1"] * 3


async def test_gives_up_after_three_retries(respx_mock):
    route = respx_mock.post(f"{API}/lives/{LIVE_ID}/my-cart/items").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(PlatformError) as e:
        await add(client())
    assert e.value.code == "NETWORK_ERROR" and route.call_count == 4


async def test_409_maps_to_price_changed(respx_mock):
    price_changed = ENDPOINTS["POST /lives/{liveId}/orders"]["priceChangedExample"]["response"]
    route = respx_mock.post(f"{API}/lives/{LIVE_ID}/orders").mock(
        return_value=httpx.Response(409, json=price_changed)
    )
    with pytest.raises(PlatformError) as e:
        await place(client())
    assert e.value.code == "PRICE_CHANGED" and e.value.status == 409
    assert e.value.data["quote"]["total"] == 1520000
    assert route.call_count == 1


async def test_quote_sends_no_idempotency_key(respx_mock):
    route = respx_mock.post(f"{API}/lives/{LIVE_ID}/quote").mock(return_value=ok(QUOTE_DATA))
    quote = await client().quote(LIVE_ID, [{"liveProductId": "a1000000-0000-4000-8000-000000000002", "quantity": 1}], "LIVE200K")
    headers = route.calls.last.request.headers
    assert quote.total == 1410000 and len(quote.lines) == 1
    assert headers["X-Agent-Client"] == "livedeal" and headers["Authorization"] == "Bearer tok"
    assert "Idempotency-Key" not in headers


async def test_resolve_link_and_exchange_code_send_no_idempotency_key(respx_mock):
    resolve_route = respx_mock.post(f"{API}/links/resolve").mock(
        return_value=ok(ENDPOINTS["POST /links/resolve"]["response"]["data"])
    )
    res = await client().resolve_link(f"https://platform.test/live/{LIVE_ID}")
    assert res.live_id == LIVE_ID
    assert "Idempotency-Key" not in resolve_route.calls.last.request.headers

    exch_route = respx_mock.post(f"{API}/grants/exchange").mock(
        return_value=ok(ENDPOINTS["POST /grants/exchange"]["response"]["data"])
    )
    info = await AgentApiClient.exchange_code(BASE, "livedeal", "secret", "code-1")
    assert info.grant_token == "gt_4m9QkR2xV7pL1nZ8"
    assert exch_route.calls.last.request.headers["X-Agent-Client"] == "livedeal"
    assert "Idempotency-Key" not in exch_route.calls.last.request.headers


async def test_place_order_uses_operation_id_as_key(respx_mock):
    route = respx_mock.post(f"{API}/lives/{LIVE_ID}/orders").mock(return_value=ok(ORDER_DATA))
    order = await place(client(), op_id="order:task_01J9:2", expected_total=1410000)
    req = route.calls.last.request
    body = json.loads(req.content)
    assert req.headers["Idempotency-Key"] == "order:task_01J9:2"
    assert body["operationId"] == "order:task_01J9:2"
    assert body["expectedTotal"] == 1410000
    assert "addressId" not in body
    assert order.operation_id == "order:task_01J9:2"


async def test_by_operation_404_is_none(respx_mock):
    not_found = ENDPOINTS["GET /orders/by-operation/{operationId}"]["notFoundExample"]
    respx_mock.get(f"{API}/orders/by-operation/order:t1:1").mock(
        return_value=httpx.Response(404, json=not_found)
    )
    assert await client().get_order_by_operation("order:t1:1") is None

    respx_mock.get(f"{API}/orders/by-operation/order:task_01J9:2").mock(
        return_value=ok(ENDPOINTS["GET /orders/by-operation/{operationId}"]["response"]["data"])
    )
    found = await client().get_order_by_operation("order:task_01J9:2")
    assert found is not None and found.order_code == "SC-20261127-0001"


async def test_get_snapshot_and_media_token(respx_mock):
    respx_mock.get(f"{API}/lives/{LIVE_ID}/snapshot").mock(return_value=ok(SNAPSHOT_DATA))
    snap = await client().get_snapshot(LIVE_ID)
    assert isinstance(snap, Snapshot) and snap.cursor == "e7f3a1:3" and len(snap.items) == 3

    respx_mock.get(f"{API}/lives/{LIVE_ID}/media-token").mock(return_value=ok(MEDIA_TOKEN_DATA))
    mt = await client().get_media_token(LIVE_ID)
    assert isinstance(mt, MediaToken) and mt.host_identity == MEDIA_TOKEN_DATA["hostIdentity"]
    assert mt.identity == MEDIA_TOKEN_DATA["identity"]


async def test_side_effect_endpoints_send_idempotency_key_and_match_contract(respx_mock):
    c_route = respx_mock.post(f"{API}/lives/{LIVE_ID}/comments").mock(
        return_value=ok(ENDPOINTS["POST /lives/{liveId}/comments"]["response"]["data"])
    )
    await client().post_comment(LIVE_ID, "Shop ơi, dung tích bao nhiêu lít ạ?", "ask:t1:p1:capacity_liter:1")
    assert c_route.calls.last.request.headers["Idempotency-Key"] == "ask:t1:p1:capacity_liter:1"
    assert json.loads(c_route.calls.last.request.content) == {"text": "Shop ơi, dung tích bao nhiêu lít ạ?"}

    add_route = respx_mock.post(f"{API}/lives/{LIVE_ID}/my-cart/items").mock(
        return_value=ok(ENDPOINTS["POST /lives/{liveId}/my-cart/items"]["response"]["data"])
    )
    res = await client().add_to_cart(LIVE_ID, "lp1", 1, "cart:t1:lp1:1")
    assert res["added"] is True
    assert add_route.calls.last.request.headers["Idempotency-Key"] == "cart:t1:lp1:1"
    assert json.loads(add_route.calls.last.request.content) == {"liveProductId": "lp1", "quantity": 1}

    del_route = respx_mock.delete(f"{API}/lives/{LIVE_ID}/my-cart/items/ci1").mock(
        return_value=ok(ENDPOINTS["DELETE /lives/{liveId}/my-cart/items/{itemId}"]["response"]["data"])
    )
    await client().remove_from_cart(LIVE_ID, "ci1", "uncart:t1:ci1")
    assert del_route.calls.last.request.headers["Idempotency-Key"] == "uncart:t1:ci1"

    cancel_route = respx_mock.post(f"{API}/orders/o1/cancel").mock(
        return_value=ok(ENDPOINTS["POST /orders/{orderId}/cancel"]["response"]["data"])
    )
    await client().cancel_order("o1", "cancel:o1")
    assert cancel_route.calls.last.request.headers["Idempotency-Key"] == "cancel:o1"


async def test_cursor_expired_raises(respx_mock):
    expired = CONTRACT["events"]["cursorExpired"]
    respx_mock.get(f"{API}/lives/{LIVE_ID}/events").mock(
        return_value=httpx.Response(expired["httpStatus"], json=expired["body"])
    )
    with pytest.raises(PlatformError) as e:
        async for _ in client().stream_events(LIVE_ID, "old:1"):
            pass
    assert e.value.code == "CURSOR_EXPIRED" and e.value.status == 410


async def test_reconnect_uses_string_cursor(respx_mock):
    route = respx_mock.get(f"{API}/lives/{LIVE_ID}/events").mock(
        side_effect=[
            sse(event(4, live_id=LIVE_ID), event(5, live_id=LIVE_ID), prefix=": ping\n\n"),
            httpx.ConnectError("dropped"),
            sse(event(6, "LIVE_ENDED", live_id=LIVE_ID)),
        ]
    )
    seen = [e.cursor async for e in client().stream_events(LIVE_ID, "e7f3a1:3")]
    assert seen == ["e7f3a1:4", "e7f3a1:5", "e7f3a1:6"]
    assert route.calls[0].request.url.params["cursor"] == "e7f3a1:3"
    assert route.calls[2].request.url.params["cursor"] == "e7f3a1:5"


async def test_reconnect_prefers_committed_get_cursor(respx_mock):
    committed = ["e7f3a1:3"]
    route = respx_mock.get(f"{API}/lives/{LIVE_ID}/events").mock(
        side_effect=[
            sse(event(4, live_id=LIVE_ID), event(5, live_id=LIVE_ID)),
            httpx.ConnectError("dropped"),
            sse(event(5, live_id=LIVE_ID), event(6, "LIVE_ENDED", live_id=LIVE_ID)),
        ]
    )
    seen = []
    async for ev in client().stream_events(LIVE_ID, "e7f3a1:3", get_cursor=lambda: committed[0]):
        seen.append(ev.cursor)
        if ev.cursor == "e7f3a1:4":
            committed[0] = "e7f3a1:4"
    assert route.calls[2].request.url.params["cursor"] == "e7f3a1:4"
    assert "e7f3a1:6" in seen


async def test_grant_event_does_not_move_cursor(respx_mock):
    grant_ev = CONTRACT["events"]["grantExamples"][0]  # ORDER_STATUS_CHANGED, seq=None, cursor=None
    route = respx_mock.get(f"{API}/lives/{LIVE_ID}/events").mock(
        side_effect=[
            sse(event(4, live_id=LIVE_ID), grant_ev),
            httpx.ConnectError("dropped"),
            sse(event(5, "LIVE_ENDED", live_id=LIVE_ID)),
        ]
    )
    seen = [(e.type, e.cursor) async for e in client().stream_events(LIVE_ID, "e7f3a1:3")]
    assert seen == [("LIVE_PRODUCT_CHANGED", "e7f3a1:4"), ("ORDER_STATUS_CHANGED", None), ("LIVE_ENDED", "e7f3a1:5")]
    assert route.calls[2].request.url.params["cursor"] == "e7f3a1:4"


async def test_stream_stops_when_grant_is_revoked_on_connect(respx_mock):
    respx_mock.get(f"{API}/lives/{LIVE_ID}/events").mock(return_value=err(401, "GRANT_REVOKED"))
    with pytest.raises(PlatformError) as e:
        async for _ in client().stream_events(LIVE_ID, "e7f3a1:7"):
            pass
    assert e.value.code == "GRANT_REVOKED"


async def test_stream_skips_a_broken_envelope_and_retries_408_429(respx_mock):
    respx_mock.get(f"{API}/lives/{LIVE_ID}/events").mock(
        side_effect=[
            err(429, "RATE_LIMITED"),
            httpx.Response(408),
            sse({"seq": "nonsense"}, event(9, "LIVE_ENDED", live_id=LIVE_ID)),
        ]
    )
    assert [e.seq async for e in client().stream_events(LIVE_ID, "e7f3a1:8")] == [9]


async def test_contract_examples_parse(respx_mock):
    respx_mock.get(f"{API}/lives/{LIVE_ID}").mock(return_value=ok(ENDPOINTS["GET /lives/{liveId}"]["response"]["data"]))
    respx_mock.get(f"{API}/lives/{LIVE_ID}/snapshot").mock(return_value=ok(SNAPSHOT_DATA))
    respx_mock.get(f"{API}/lives/{LIVE_ID}/cart").mock(return_value=ok(ENDPOINTS["GET /lives/{liveId}/cart"]["response"]["data"]))
    respx_mock.get(f"{API}/lives/{LIVE_ID}/vouchers").mock(return_value=ok(ENDPOINTS["GET /lives/{liveId}/vouchers"]["response"]["data"]))
    respx_mock.get(f"{API}/me/vouchers").mock(return_value=ok(ENDPOINTS["GET /me/vouchers"]["response"]["data"]))
    respx_mock.get(f"{API}/lives/{LIVE_ID}/media-token").mock(return_value=ok(MEDIA_TOKEN_DATA))
    respx_mock.post(f"{API}/lives/{LIVE_ID}/quote").mock(return_value=ok(QUOTE_DATA))
    respx_mock.get(f"{API}/orders/o1").mock(return_value=ok(ENDPOINTS["GET /orders/{orderId}"]["response"]["data"]))

    c = client()
    assert isinstance(await c.get_live(LIVE_ID), Live)
    assert isinstance(await c.get_snapshot(LIVE_ID), Snapshot)
    assert len(await c.get_cart(LIVE_ID)) == 1
    live_vouchers = await c.get_live_vouchers(LIVE_ID)
    my_vouchers = await c.get_my_vouchers()
    assert all(isinstance(v, Voucher) for v in live_vouchers + my_vouchers)
    assert isinstance(await c.get_media_token(LIVE_ID), MediaToken)
    assert isinstance(await c.quote(LIVE_ID, [], "LIVE200K"), Quote)
    assert isinstance(await c.get_order("o1"), Order)


async def test_fake_platform_supports_snapshot_quote_order_and_stream():
    fp = FakePlatform()
    snap = await fp.get_snapshot(fp.live.live_id)
    assert snap.cursor == "e7f3a1:3" and len(snap.items) == 3

    af_id = "a1000000-0000-4000-8000-000000000002"
    q = await fp.quote(fp.live.live_id, [{"liveProductId": af_id, "quantity": 1}], None)
    assert q.total == 1_610_000

    live200k = Voucher.model_validate(
        ENDPOINTS["GET /lives/{liveId}/vouchers"]["response"]["data"]["vouchers"][0]
    )
    fp.start_voucher(live200k)
    q2 = await fp.quote(fp.live.live_id, [{"liveProductId": af_id, "quantity": 1}], "LIVE200K")
    assert q2.total == 1_410_000 and q2.voucher_applied == "LIVE200K"

    order = await fp.place_order(
        fp.live.live_id,
        operation_id="order:t1:1",
        items=[{"liveProductId": af_id, "quantity": 1}],
        voucher_code="LIVE200K",
        payment_method="COD",
        expected_total=1_410_000,
    )
    assert await fp.get_order_by_operation("order:t1:1") == order
    assert await fp.get_order_by_operation("order:t1:missing") is None
