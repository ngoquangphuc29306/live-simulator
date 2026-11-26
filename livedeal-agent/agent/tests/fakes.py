"""Builders for Agent API wire responses (spec 6.4, 6.5)."""
import json

import httpx


def ok(data):
    return httpx.Response(200, json={"success": True, "data": data, "error": None})


def err(status, code, data=None):
    return httpx.Response(status, json={"success": False, "data": data,
                                        "error": {"code": code, "message": code}})


def event(seq, type="CHAT_MESSAGE", **payload):
    return {"schemaVersion": "1", "eventId": f"evt_{seq}", "seq": seq, "liveId": "L1", "type": type,
            "occurredAt": "2026-12-01T10:00:00Z", "entityVersion": None, "payload": payload}


def sse(*events, prefix=""):
    body = prefix + "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())
