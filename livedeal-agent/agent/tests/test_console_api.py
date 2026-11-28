"""Console API against a fake platform and runtime. Needs the Agent's PostgreSQL, like test_db."""
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from livedeal.config import Settings
from livedeal.console_api import RequestDraft, create_app
from livedeal.db import Database, TraceLogger
from livedeal.models import GrantInfo, ResolvedLink, SpecConstraint, Wire
from livedeal.platform_client import PlatformError

pytestmark = pytest.mark.postgres

LIVE = "3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b"
SHOP = "9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e"
ALL_SCOPES = ["live.read", "live.comment", "cart.write", "order"]


class FakePlatform:
    def __init__(self):
        self.accounts = {"code-a": "account-a", "code-a2": "account-a", "code-b": "account-b"}
        self.scopes = ALL_SCOPES

    async def exchange(self, code):
        return GrantInfo(grant_token=f"gt-{code}", account_id=self.accounts[code], scopes=self.scopes,
                         limits={"maxOrderTotalVnd": 2_000_000}, expires_at=datetime.now(UTC) + timedelta(days=7))

    def client(self, grant_token):
        return self

    async def resolve_link(self, url):
        if "/store/" in url:
            return ResolvedLink(type="shop", shop_id=url.rsplit("/", 1)[1])
        return ResolvedLink(type="live", live_id=LIVE, shop_id=SHOP, status="live")

    async def get_default_address(self):
        return {"hasDefault": False}

    async def aclose(self):
        pass


class FakeRuntime:
    def __init__(self):
        self.states, self.actions, self.clarifications = {}, [], []
        self.started = []

    async def parse_request(self, text_, max_total_vnd):
        return RequestDraft(product_query="nồi chiên không dầu", category="noi_chien_khong_dau",
                            specs=[SpecConstraint(key="capacity_liter", op=">=", value=5)],
                            clarifications=list(self.clarifications))

    async def start(self, task, grant_id, deadline_at):
        self.started.append((task.task_id, grant_id, deadline_at))
        self.states[task.task_id] = {"status": "WATCHING"}

    async def submit_user_action(self, task_id, payload):
        self.actions.append((task_id, payload))

    async def get_state(self, task_id):
        return self.states.get(task_id)


@pytest.fixture
async def db():
    url = Settings().database_url
    schema = f"test_{uuid.uuid4().hex}"
    admin = Database(url)
    async with admin.engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    database = Database(url, connect_args={"server_settings": {"search_path": schema}})
    await database.init()
    yield database
    await database.close()
    async with admin.engine.begin() as conn:
        await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    await admin.close()


@pytest.fixture
def env(db):
    platform, runtime = FakePlatform(), FakeRuntime()
    settings = Settings(_env_file=None, token_enc_key=Fernet.generate_key().decode(),
                        agent_public_url="https://agent.test", platform_base_url="https://shop.test")
    app = create_app(settings, db, runtime, exchange=platform.exchange, platform=platform.client)
    return app, platform, runtime, db


def browser(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://agent.test")


async def connect(client, code="code-a"):
    start = await client.get("/api/connect/start")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return await client.get("/api/connect/callback", params={"code": code, "state": state})


def draft(**over):
    body = {"text": "nồi chiên ít nhất 5 lít", "live_url": f"https://shop.test/live/{LIVE}", "quantity": 1,
            "max_total_vnd": 1_500_000, "close_mode": "confirm_first",
            "permissions": {"askSeller": True, "addToCart": True, "placeOrder": True, "claimVoucher": False}}
    return body | over


async def test_callback_rejects_bad_state(env):
    async with browser(env[0]) as client:
        await client.get("/api/connect/start")
        response = await client.get("/api/connect/callback", params={"code": "code-a", "state": "forged"})
        assert response.status_code == 400
        assert (await client.get("/api/me")).status_code == 401


async def test_connect_start_redirects_to_the_platform(env):
    async with browser(env[0]) as client:
        location = urlparse((await client.get("/api/connect/start")).headers["location"])
        assert (location.netloc, location.path) == ("shop.test", "/connect-agent")
        assert parse_qs(location.query)["app"] == ["livedeal"]


async def test_session_cookie_flags(env):
    async with browser(env[0]) as client:
        response = await connect(client)
        assert response.status_code == 303
        cookie = next(h for h in response.headers.get_list("set-cookie") if h.startswith("session="))
        for flag in ("HttpOnly", "Secure", "SameSite=lax"):
            assert flag.lower() in cookie.lower()
        me = (await client.get("/api/me")).json()
        assert me["accountId"] == "account-a" and me["hasDefaultAddress"] is False and "gt-" not in str(me)


async def test_grant_token_is_stored_encrypted(env):
    app, _, _, db = env
    async with browser(app) as client:
        await connect(client)
    async with db.engine.connect() as conn:
        stored = (await conn.execute(text("select token_enc from grants"))).scalar_one()
    assert "gt-code-a" not in stored


async def test_tampered_session_is_401(env):
    async with browser(env[0]) as client:
        client.cookies.set("session", "not-a-session", domain="agent.test")
        assert (await client.get("/api/me")).status_code == 401


@pytest.mark.parametrize("change, code", [
    ({"permissions": {"claimVoucher": True}}, "PERMISSION_NOT_GRANTED"),
    ({"max_total_vnd": 2_000_001}, "OVER_GRANT_LIMIT"),
    ({"shop_url": "https://shop.test/store/11111111-1111-4111-8111-111111111111"}, "SHOP_MISMATCH"),
    ({"close_mode": "auto_order", "permissions": {"askSeller": True}}, "AUTO_ORDER_NEEDS_PERMISSION"),
    ({"live_url": f"https://shop.test/store/{SHOP}"}, "UNSUPPORTED_LINK"),
])
async def test_draft_rejections(env, change, code):
    async with browser(env[0]) as client:
        await connect(client)
        response = await client.post("/api/tasks/draft", json=draft(**change))
        assert (response.status_code, response.json()["code"]) == (400, code)


async def test_draft_then_start_then_actions(env):
    app, _, runtime, _ = env
    async with browser(app) as client:
        await connect(client)
        created = await client.post("/api/tasks/draft", json=draft(shop_url=f"https://shop.test/store/{SHOP}"))
        assert created.status_code == 200
        body = created.json()
        task_id = body["task"]["taskId"]
        # Link, price, quantity and permissions come from the form, never from the model.
        assert body["task"]["liveId"] == LIVE and body["task"]["hard"]["maxTotalVnd"] == 1_500_000
        assert body["clarifications"] == []

        assert (await client.post(f"/api/tasks/{task_id}/start", json={})).status_code == 202
        for action, payload, kind in [("confirm", {"card_id": "c1"}, "USER_CONFIRMED"),
                                      ("reject", {"card_id": "c1"}, "USER_REJECTED"),
                                      ("answer", {"question_id": "q1", "answer": "ok"}, "USER_ANSWERED"),
                                      ("stop", {}, "USER_STOPPED")]:
            assert (await client.post(f"/api/tasks/{task_id}/{action}", json=payload)).status_code == 202
            assert runtime.actions[-1][0] == task_id and runtime.actions[-1][1]["type"] == kind

        shown = (await client.get(f"/api/tasks/{task_id}")).json()
        assert shown["status"] == "WATCHING"
        assert [t["taskId"] for t in (await client.get("/api/tasks")).json()["tasks"]] == [task_id]


async def test_start_blocked_with_clarifications(env):
    app, _, runtime, _ = env
    runtime.clarifications = ["Bạn muốn loại nào?"]
    async with browser(app) as client:
        await connect(client)
        task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        response = await client.post(f"/api/tasks/{task_id}/start", json={})
        assert (response.status_code, response.json()["code"]) == (409, "CLARIFICATIONS_PENDING")
        assert runtime.states == {}


async def test_second_running_task_is_409_across_grants_of_one_account(env):
    app, _, runtime, _ = env
    async with browser(app) as first, browser(app) as second:
        await connect(first)
        await connect(second, "code-a2")
        one = (await first.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        two = (await second.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        assert (await first.post(f"/api/tasks/{one}/start", json={})).status_code == 202
        blocked = await second.post(f"/api/tasks/{two}/start", json={})
        assert (blocked.status_code, blocked.json()["code"]) == (409, "TASK_RUNNING")
        # Once the first is finished the next one may start.
        runtime.states[one] = {"status": "ENDED"}
        assert (await second.post(f"/api/tasks/{two}/start", json={})).status_code == 202


async def test_a_started_task_cannot_be_started_again(env):
    async with browser(env[0]) as client:
        await connect(client)
        task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await client.post(f"/api/tasks/{task_id}/start", json={})
        assert (await client.post(f"/api/tasks/{task_id}/start", json={})).status_code == 409


async def test_other_grant_cannot_read_or_act_on_a_task(env):
    app, _, runtime, _ = env
    async with browser(app) as owner, browser(app) as other:
        await connect(owner)
        await connect(other, "code-b")
        task_id = (await owner.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        for method, path in [("GET", ""), ("GET", "/timeline"), ("POST", "/start"), ("POST", "/stop")]:
            response = await other.request(method, f"/api/tasks/{task_id}{path}", json={} if method == "POST" else None)
            assert response.status_code == 404, path
        assert runtime.actions == []


async def test_posts_must_be_json_so_other_sites_cannot_forge_them(env):
    async with browser(env[0]) as client:
        await connect(client)
        task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        form = await client.post(f"/api/tasks/{task_id}/stop", data={"a": "b"})
        empty = await client.post(f"/api/tasks/{task_id}/stop")
        assert (form.status_code, empty.status_code) == (415, 415)


async def test_timeline_streams_trace_rows_and_ends_with_the_task(env):
    app, _, runtime, db = env
    async with browser(app) as client:
        await connect(client)
        task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await TraceLogger(db).log(task_id, "decide", "ASK_SELLER", ["Ghim AF-500"], {}, 12)
        runtime.states[task_id] = {"status": "ENDED"}
        response = await client.get(f"/api/tasks/{task_id}/timeline")
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.text.count("ASK_SELLER") == 1 and response.text.endswith("event: end\ndata: {}\n\n")


async def test_runtime_gets_the_grant_and_deadline(env):
    app, _, runtime, db = env
    async with browser(app) as client:
        await connect(client)
        body = draft(deadline_at="2027-01-01T10:00:00Z")
        task_id = (await client.post("/api/tasks/draft", json=body)).json()["task"]["taskId"]
        await client.post(f"/api/tasks/{task_id}/start", json={})
    async with db.engine.connect() as conn:
        grant_id = (await conn.execute(text("select id from grants"))).scalar_one()
    assert runtime.started == [(task_id, grant_id, datetime(2027, 1, 1, 10, tzinfo=UTC))]


async def test_state_is_shown_with_snake_case_names(env):
    """B7 may hand back Wire models; the page always reads card_id, not cardId."""
    app, _, runtime, _ = env
    class Card(Wire):
        card_id: str
        total: int

    async with browser(app) as client:
        await connect(client)
        task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await client.post(f"/api/tasks/{task_id}/start", json={})
        runtime.states[task_id] = {"status": "AWAITING_CONFIRMATION", "card": Card(card_id="c1", total=5),
                                   "seen_event_ids": ["x"]}
        shown = (await client.get(f"/api/tasks/{task_id}")).json()
        assert shown["card"] == {"card_id": "c1", "total": 5}
        assert "seen_event_ids" not in shown


async def test_reconnecting_keeps_the_account_tasks(env):
    app, _, runtime, _ = env
    async with browser(app) as old:
        await connect(old)
        task_id = (await old.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await old.post(f"/api/tasks/{task_id}/start", json={})
    async with browser(app) as new, browser(app) as stranger:
        await connect(new, "code-a2")
        await connect(stranger, "code-b")
        assert (await new.post(f"/api/tasks/{task_id}/stop", json={})).status_code == 202
        assert (await stranger.get(f"/api/tasks/{task_id}")).status_code == 404


async def test_a_task_the_runtime_forgot_does_not_block_new_ones(env):
    app, _, runtime, _ = env
    async with browser(app) as client:
        await connect(client)
        one = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await client.post(f"/api/tasks/{one}/start", json={})
        runtime.states.clear()
        two = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        assert (await client.post(f"/api/tasks/{two}/start", json={})).status_code == 202
        assert (await client.get(f"/api/tasks/{one}")).json()["status"] == "ENDED"


@pytest.mark.parametrize("params", [{"state": "$state", "code": "bad-code"}, {"state": "$state"}])
async def test_failed_connect_goes_back_to_the_page(env, params):
    app, platform, _, _ = env

    async def refuse(code):
        raise PlatformError("INVALID_CODE", 400)

    app_failing = create_app(Settings(_env_file=None, token_enc_key=Fernet.generate_key().decode()), env[3],
                             env[2], exchange=refuse, platform=platform.client)
    async with browser(app_failing) as client:
        start = await client.get("/api/connect/start")
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        response = await client.get("/api/connect/callback", params={k: v.replace("$state", state) for k, v in params.items()})
        assert (response.status_code, response.headers["location"]) == (303, "/?error=connect")


async def test_start_rechecks_the_current_connection(env):
    app, platform, runtime, _ = env
    async with browser(app) as full:
        await connect(full)
        task_id = (await full.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
    platform.scopes = ["live.read", "live.comment"]
    async with browser(app) as limited:
        await connect(limited, "code-a2")
        response = await limited.post(f"/api/tasks/{task_id}/start", json={})
        assert (response.status_code, response.json()["code"]) == (400, "PERMISSION_NOT_GRANTED")
        assert runtime.started == []


async def test_task_list_shows_what_the_runtime_says(env):
    app, _, runtime, _ = env
    async with browser(app) as client:
        await connect(client)
        one = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        await client.post(f"/api/tasks/{one}/start", json={})
        two = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        runtime.states[one] = {"status": "AWAITING_CONFIRMATION"}
        tasks = {t["taskId"]: t["status"] for t in (await client.get("/api/tasks")).json()["tasks"]}
        assert tasks == {one: "AWAITING_CONFIRMATION", two: "DRAFT"}


async def test_the_eleventh_running_task_in_the_system_is_refused(env):
    app, platform, runtime, _ = env
    platform.accounts |= {f"code-{n}": f"account-{n}" for n in range(11)}
    statuses = []
    for n in range(11):
        async with browser(app) as client:
            await connect(client, f"code-{n}")
            task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
            response = await client.post(f"/api/tasks/{task_id}/start", json={})
            statuses.append(response.status_code)
    assert statuses == [202] * 10 + [409] and response.json()["code"] == "SYSTEM_BUSY"
    # A finished task frees its place.
    runtime.states[next(iter(runtime.states))] = {"status": "ENDED"}
    async with browser(app) as client:
        await connect(client, "code-10")
        task_id = (await client.post("/api/tasks/draft", json=draft())).json()["task"]["taskId"]
        assert (await client.post(f"/api/tasks/{task_id}/start", json={})).status_code == 202


async def test_pages_are_served(env):
    async with browser(env[0]) as client:
        page = await client.get("/")
        assert page.status_code == 200 and "LiveDeal" in page.text
        assert (await client.get("/static/app.js")).status_code == 200
