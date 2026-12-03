"""Only a refusal the contract names may start a new order: anything else might already have one."""
import httpx
import pytest

from livedeal.gateway import ToolGateway
from livedeal.platform_client import PlatformError
from tests.fakes import ENDPOINTS, FakePlatform
from tests.test_platform_client import API, client, place

OP = "order:t1:1"


def sending_state(fp: FakePlatform) -> dict:
    from tests.test_gateway import make_task

    request = {"live_id": fp.live.live_id, "operation_id": OP,
               "items": [{"liveProductId": next(iter(fp.items)), "quantity": 1}],
               "voucher_code": None, "payment_method": "COD", "expected_total": 1}
    return {"task": make_task(), "pending_order": {"operation_id": OP, "request": request}, "order_attempt": 1}


async def send(error: PlatformError):
    fp = FakePlatform()
    fp.order_side_effects = [error]
    return await ToolGateway(fp).send_order(sending_state(fp))


@pytest.mark.parametrize("code, status", [
    ("HTTP_408", 408), ("HTTP_400", 400), ("HTTP_409", 409), ("SOMETHING_NEW", 409),
    ("RATE_LIMITED", 429), ("DOWNSTREAM_UNAVAILABLE", 502),
])
async def test_an_unclear_answer_keeps_the_same_operation(code, status):
    result, patch = await send(PlatformError(code, status))
    assert result.status == "TRANSIENT_ERROR"
    # Same operation kept for reconcile/resend, marked as possibly delivered.
    assert set(patch) == {"pending_order"} and patch["pending_order"]["sent"] is True


@pytest.mark.parametrize("code, status", [
    ("PRICE_CHANGED", 409), ("OUT_OF_STOCK", 409), ("VOUCHER_EXHAUSTED", 409), ("VOUCHER_INVALID", 400),
])
async def test_a_named_refusal_starts_a_new_attempt(code, status):
    result, patch = await send(PlatformError(code, status))
    assert result.status == "REJECTED"
    assert (patch["order_attempt"], patch["pending_order"]) == (2, None)
    assert not patch.get("stopped")


@pytest.mark.parametrize("code, status", [
    ("GRANT_INVALID", 401), ("SCOPE_MISSING", 403), ("NO_DEFAULT_ADDRESS", 409), ("INVALID_REQUEST", 400),
    ("IDEMPOTENCY_KEY_REUSED", 422), ("NOT_FOUND", 404), ("LIVE_ENDED", 409),
])
async def test_a_refusal_that_cannot_change_stops_the_task(code, status):
    result, patch = await send(PlatformError(code, status))
    assert result.status == "REJECTED"
    assert patch["stopped"] is True and patch["pending_order"] is None


async def test_placing_an_order_posts_once(respx_mock):
    route = respx_mock.post(url__regex=rf"{API}/lives/.*/orders").mock(return_value=httpx.Response(502))
    with pytest.raises(PlatformError):
        await place(client())
    assert route.call_count == 1


async def test_only_the_platforms_not_found_means_there_is_no_order(respx_mock):
    url = f"{API}/orders/by-operation/{OP}"
    respx_mock.get(url).mock(return_value=httpx.Response(404, text="<html>proxy</html>"))
    with pytest.raises(PlatformError):
        await client().get_order_by_operation(OP)

    body = {"success": False, "data": None, "error": {"code": "NOT_FOUND", "message": "no order"}}
    respx_mock.get(url).mock(return_value=httpx.Response(404, json=body))
    assert await client().get_order_by_operation(OP) is None
    assert "GET /orders/by-operation/{operationId}" in ENDPOINTS
