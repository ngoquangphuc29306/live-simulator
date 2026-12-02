"""The frozen Agent API contract (docs/contract/agent-api-examples.json) must stay self-consistent.

The .NET side reads the same file (Plan A, ContractShape tests).
"""
import json
import pathlib
import re
from datetime import datetime

import pytest

from livedeal.models import (
    CartItem,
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

CONTRACT = json.loads((pathlib.Path(__file__).parents[3] / "docs/contract/agent-api-examples.json").read_text(encoding="utf-8"))
ENDPOINTS = CONTRACT["endpoints"]
SCHEMAS = CONTRACT["schemas"]
SNAPSHOT = ENDPOINTS["GET /lives/{liveId}/snapshot"]["response"]["data"]
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def has_required(obj: dict, schema: str):
    missing = [f for f in SCHEMAS[schema]["required"] if f not in obj]
    assert not missing, (schema, missing)


def check_quote(q: dict):
    has_required(q, "Quote")
    parsed = Quote.model_validate(q)
    assert parsed.total == max(0, parsed.subtotal - parsed.discount) + parsed.shipping_fee
    assert parsed.subtotal == sum(line.unit_price * line.quantity for line in parsed.lines)


def test_every_uuid_is_valid():
    text = json.dumps(CONTRACT, ensure_ascii=False)
    ids = set(re.findall(r"\b[0-9a-z]{8}-[0-9a-z]{4}-[0-9a-z]{4}-[0-9a-z]{4}-[0-9a-z]{12}\b", text))
    assert ids and not [i for i in ids if not UUID.fullmatch(i)]


def test_every_endpoint_declares_a_scope():
    assert not [name for name, e in ENDPOINTS.items() if "scope" not in e]


def test_snapshot_and_cart_items_match_schemas():
    has_required(SNAPSHOT, "Snapshot")
    has_required(SNAPSHOT["live"], "Live")
    snap = Snapshot.model_validate(SNAPSHOT)
    assert snap.cursor == SNAPSHOT["cursor"]
    for item in SNAPSHOT["items"] + ENDPOINTS["GET /lives/{liveId}/cart"]["response"]["data"]["items"]:
        assert isinstance(item, dict)
        has_required(item, "CartItem")
        CartItem.model_validate(item)
    for name in ("GET /lives/{liveId}/vouchers", "GET /me/vouchers"):
        for v in ENDPOINTS[name]["response"]["data"]["vouchers"]:
            has_required(v, "Voucher")
            Voucher.model_validate(v)
    for live in ENDPOINTS["GET /lives"]["response"]["data"]["lives"]:
        has_required(live, "Live")
        Live.model_validate(live)
    for creator in ENDPOINTS["GET /creators"]["response"]["data"]["creators"]:
        has_required(creator, "Creator")
        Creator.model_validate(creator)


def test_money_adds_up_and_order_matches_its_quote():
    quote = ENDPOINTS["POST /lives/{liveId}/quote"]["response"]["data"]
    check_quote(quote)
    check_quote(ENDPOINTS["POST /lives/{liveId}/quote"]["invalidVoucherResponse"]["data"])
    rejected = ENDPOINTS["POST /lives/{liveId}/orders"]["priceChangedExample"]
    check_quote(rejected["response"]["data"]["quote"])
    order = ENDPOINTS["POST /lives/{liveId}/orders"]
    body = order["request"]["body"]
    assert body["expectedTotal"] == quote["total"] == order["response"]["data"]["total"]
    assert order["request"]["headers"]["Idempotency-Key"] == body["operationId"]
    assert rejected["request"]["body"]["operationId"] != body["operationId"]  # a new attempt after a clear rejection


def test_live_events_follow_the_snapshot_cursor_in_order():
    epoch, seq = SNAPSHOT["cursor"].split(":")
    seq = int(seq)
    versions = {i["liveProductId"]: i["version"] for i in SNAPSHOT["items"]}
    previous = None
    for ev in CONTRACT["events"]["liveExamples"]:
        has_required(ev, "Event")
        parsed = Event.model_validate(ev)
        seq += 1
        assert parsed.seq == seq
        assert parsed.cursor == f"{epoch}:{seq}" and parsed.event_id == f"{parsed.live_id}:{epoch}:{seq}"
        at = datetime.fromisoformat(ev["occurredAt"].replace("Z", "+00:00"))
        assert previous is None or at >= previous
        previous = at
        item = ev["payload"].get("item")
        if item:
            CartItem.model_validate(item)
            if ev["type"] == "LIVE_PRODUCT_CHANGED":
                assert item["version"] == versions[item["liveProductId"]] + 1 == ev["entityVersion"]
            versions[item["liveProductId"]] = item["version"]
        voucher = ev["payload"].get("voucher")
        if voucher:
            Voucher.model_validate(voucher)
    Event.model_validate(CONTRACT["events"]["liveStartedExample"])


def test_private_data_never_reaches_the_shared_live_log():
    for ev in CONTRACT["events"]["liveExamples"]:
        voucher = ev["payload"].get("voucher")
        if voucher:
            assert voucher["targetAccountId"] is None and voucher["inWallet"] is None
        assert ev["type"] not in ("ORDER_STATUS_CHANGED", "GRANT_REVOKED")
    for ev in CONTRACT["events"]["grantExamples"]:
        has_required(ev, "Event")
        parsed = Event.model_validate(ev)
        assert parsed.seq is None and parsed.cursor is None and parsed.event_id.startswith("grant:")
        voucher = ev["payload"].get("voucher")
        if voucher:
            Voucher.model_validate(voucher)


@pytest.mark.parametrize("model, path", [
    (GrantInfo, ("POST /grants/exchange", "response")),
    (ResolvedLink, ("POST /links/resolve", "response")),
    (ResolvedLink, ("POST /links/resolve", "shopLinkResponse")),
    (Live, ("GET /lives/{liveId}", "response")),
    (Snapshot, ("GET /lives/{liveId}/snapshot", "response")),
    (MediaToken, ("GET /lives/{liveId}/media-token", "response")),
    (Quote, ("POST /lives/{liveId}/quote", "response")),
    (Quote, ("POST /lives/{liveId}/quote", "invalidVoucherResponse")),
    (Order, ("POST /lives/{liveId}/orders", "response")),
    (Order, ("GET /orders/by-operation/{operationId}", "response")),
    (Order, ("GET /orders/{orderId}", "response")),
])
def test_current_models_parse_the_examples(model, path):
    model.model_validate(ENDPOINTS[path[0]][path[1]]["data"])


def test_momo_demo_order_example_matches_order_schema():
    momo = ENDPOINTS["POST /lives/{liveId}/orders"]["momoDemoExample"]
    assert momo["request"]["body"]["paymentMethod"] == "MoMo"
    assert momo["request"]["headers"]["Idempotency-Key"] == momo["request"]["body"]["operationId"]
    data = momo["response"]["data"]
    has_required(data, "Order")
    parsed = Order.model_validate(data)
    assert parsed.payment_method == "MoMo"
    assert parsed.payment_status == "Paid"
    assert parsed.payment_transaction_id == momo["request"]["body"]["paymentTransactionId"]
