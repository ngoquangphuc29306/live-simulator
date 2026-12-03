from urllib.parse import parse_qs, urlparse

import pytest
from livedeal.db import Task
from livedeal.platform_client import PlatformError

from tests.test_console_api import browser, connect, db, draft, env

pytestmark = pytest.mark.postgres


async def consent(client, code):
    response = await client.post("/api/v1/auth/reauthorize", json={})
    assert response.status_code == 200
    start = await client.get(response.json()["connectUrl"])
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["accountId"] == ["account-a"]
    return await client.get("/api/connect/callback", params={"state": query["state"][0], "code": code})


async def test_logout_invalidates_cookie_and_bearer_without_revoking_platform_grant(env):
    app, _, _, db = env
    async with browser(app) as client, browser(app) as widget:
        await connect(client)
        assert (await client.get("/api/v1/auth/status")).json()["platformUrl"] == "https://shop.test"
        widget.headers["Authorization"] = f"Bearer {client.cookies['session']}"
        result = await widget.post("/api/v1/auth/logout", json={})
        assert result.json() == {"connected": False}
        assert (await client.get("/api/me")).status_code == 401
        assert (await widget.get("/api/v1/me/preferences")).status_code == 401
        assert not (await widget.get("/api/v1/auth/status")).json()["connected"]
        assert (await widget.post("/api/v1/auth/logout", json={})).status_code == 200


async def test_reauthorization_binds_account_preserves_history_and_rotates_session(env):
    app, platform, _, _ = env
    async with browser(app) as client, browser(app) as old:
        await connect(client)
        old.cookies.update(client.cookies)
        task = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        wrong = await consent(client, "code-b")
        assert wrong.status_code in (400, 403, 409)
        assert (await client.get("/api/me")).json()["accountId"] == "account-a"
        platform.scopes = ["live.read"]
        success = await consent(client, "code-a2")
        assert success.status_code == 200 and "livehunt:connected" in success.text
        assert (await client.get("/api/me")).json()["scopes"] == ["live.read"]
        assert (await client.get(f"/api/tasks/{task}")).status_code == 200
        assert (await old.get("/api/v1/me/preferences")).status_code == 401


async def test_platform_revocation_blocks_local_data_and_still_allows_logout(env, monkeypatch):
    app, platform, _, _ = env

    async def revoked():
        raise PlatformError("GRANT_REVOKED", 401)

    async with browser(app) as client:
        await connect(client)
        monkeypatch.setattr(platform, "get_me", revoked, raising=False)
        assert (await client.get("/api/v1/me/preferences")).status_code == 401
        assert not (await client.get("/api/v1/auth/status")).json()["connected"]
        assert (await client.post("/api/v1/auth/logout", json={})).status_code == 200


async def test_active_task_guards_reauthorization_at_start_and_callback(env):
    app, _, _, _ = env
    async with browser(app) as client:
        await connect(client)
        task = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        url = (await client.post("/api/v1/auth/reauthorize", json={})).json()["connectUrl"]
        state = parse_qs(urlparse((await client.get(url)).headers["location"]).query)["state"][0]
        assert (await client.post(f"/api/tasks/{task}/start", json={})).status_code == 202
        for response in (
            await client.post("/api/v1/auth/reauthorize", json={}),
            await client.get("/api/connect/callback", params={"state": state, "code": "code-a2"}),
        ):
            assert (response.status_code, response.json()["code"]) == (409, "TASK_RUNNING")
        assert (await client.get("/api/me")).status_code == 200


async def test_ordinary_login_can_stop_own_mission_without_changing_recovery_credentials(env):
    app, _, runtime, database = env
    async with browser(app) as client, browser(app) as stranger:
        await connect(client)
        task = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await client.post(f"/api/tasks/{task}/start", json={})
        execution_grant = runtime.started[0][1]
        assert (await client.post("/api/v1/auth/logout", json={})).status_code == 200
        await connect(client, "code-a2")
        await connect(stranger, "code-b")
        assert task in [t["taskId"] for t in (await client.get("/api/tasks")).json()["tasks"]]
        assert (await stranger.get(f"/api/tasks/{task}")).status_code == 404
        assert (await client.post(f"/api/tasks/{task}/stop", json={})).status_code == 202
        async with database.session() as session:
            assert (await session.get(Task, task)).grant_id == execution_grant


async def test_read_only_reconnect_cannot_confirm_or_disclose_for_existing_worker(env):
    app, platform, runtime, _ = env
    async with browser(app) as original, browser(app) as reader:
        await connect(original)
        task = (await original.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await original.post(f"/api/tasks/{task}/start", json={})
        platform.scopes = ["live.read"]
        await connect(reader, "code-a2")
        assert (await reader.get(f"/api/tasks/{task}")).status_code == 200
        for response in (
            await reader.post(f"/api/tasks/{task}/confirm", json={"card_id": "card"}),
            await reader.put(f"/api/tasks/{task}/buyer-facts/fact", json={"public_text": "public"}),
            await reader.post(f"/api/tasks/{task}/reject", json={"card_id": "card"}),
        ):
            assert response.status_code == 404
        assert runtime.actions == []
        revoke = await reader.request("DELETE", f"/api/tasks/{task}/payment-delegation", json={})
        assert revoke.status_code == 202
        assert (await reader.post(f"/api/tasks/{task}/stop", json={})).status_code == 202


async def test_same_browser_switch_isolates_chat_profile_and_actions(env):
    app, _, runtime, _ = env
    async with browser(app) as client:
        await connect(client)
        sid = (await client.post("/api/v1/chat/sessions", json={})).json()["sessionId"]
        task = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        assert (await client.put("/api/v1/me/preferences", json={"styleNotes": ["Préférence privée"]})).is_success
        assert (await client.post(f"/api/tasks/{task}/start", json={})).is_success
        token_a = client.cookies["session"]
        await client.post("/api/v1/auth/logout", json={})
        assert runtime.states[task]["status"] == "WATCHING"
        await connect(client, "code-b")
        assert (await client.get("/api/v1/auth/status")).json()["accountId"] == "account-b"
        assert (await client.get(f"/api/v1/chat/sessions/{sid}/messages")).status_code == 404
        assert (await client.post(f"/api/tasks/{task}/stop", json={})).status_code == 404
        assert (await client.get("/api/v1/me/preferences")).json()["styleNotes"] == []
        assert (await client.get("/api/v1/me/orders")).json()["orders"] == []
        assert (await client.get("/api/v1/me/cart")).json()["items"] == []
        assert (await client.get("/api/v1/me/preferences", headers={"Authorization": f"Bearer {token_a}"})).status_code == 401
