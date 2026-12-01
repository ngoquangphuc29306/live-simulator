"""A named model must be that model, and drafting a task cannot drain the language-model budget."""
import asyncio

import pytest

from livedeal.constraints import evaluate
from tests.test_console_api import browser, connect, db, draft, env  # noqa: F401  (fixtures)
from tests.test_constraints import item, task


def asks_for(query: str):
    wanted = task()
    return wanted.model_copy(update={"product": wanted.product.model_copy(update={"query": query})})


@pytest.mark.parametrize("category", ["noi_chien_khong_dau", None])
@pytest.mark.parametrize("name, verdict", [
    ("Nồi chiên không dầu AF-500", "PASS"), ("Nồi chiên không dầu AF500 màu đen", "PASS"),
    ("Nồi chiên không dầu AF 500", "PASS"), ("Nồi chiên không dầu AF-700", "FAIL"),
    ("Nồi chiên không dầu AF-5000", "FAIL"), ("Nồi chiên không dầu XAF-500", "FAIL"),
    ("Nồi chiên không dầu", "FAIL"),
])
def test_a_named_model_is_required_even_when_the_category_matches(category, name, verdict):
    found = item(name=name, category=category, attributes={"capacity_liter": 5.5})
    assert evaluate(asks_for("nồi chiên không dầu AF-500"), found, [], None).category == verdict


@pytest.mark.parametrize("query", ["nồi chiên không dầu 5L 1500W", "nồi chiên không dầu 5 lít",
                                   "nồi 5 lít chiên không dầu"])
def test_sizes_in_the_request_are_not_model_codes(query):
    assert evaluate(asks_for(query), item(category="noi_chien_khong_dau"), [], None).category == "PASS"


async def test_one_account_cannot_keep_drafting(env):
    app, _, runtime, _ = env
    calls = []
    parse = runtime.parse_request

    async def counted(text, max_total_vnd):
        calls.append(text)
        return await parse(text, max_total_vnd)

    runtime.parse_request = counted
    async with browser(app) as one, browser(app) as other:
        await connect(one)
        await connect(other, "code-b")
        answers = [(await one.post("/api/tasks/draft", json=draft())).status_code for _ in range(12)]
        assert answers == [200] * 10 + [429] * 2
        assert len(calls) == 10
        # the limit is per account: someone else is still served
        assert (await other.post("/api/tasks/draft", json=draft())).status_code == 200


async def test_only_a_few_drafts_are_analysed_at_once(env):
    app, _, runtime, _ = env
    gate, running = asyncio.Event(), []
    parse = runtime.parse_request

    async def slow(text, max_total_vnd):
        running.append(text)
        await gate.wait()
        return await parse(text, max_total_vnd)

    runtime.parse_request = slow
    async with browser(app) as client:
        await connect(client)
        requests = [asyncio.create_task(client.post("/api/tasks/draft", json=draft())) for _ in range(5)]
        for _ in range(100):
            await asyncio.sleep(0.01)
            if sum(r.done() for r in requests) >= 2:
                break
        assert len(running) == 3
        gate.set()
        assert sorted([(await r).status_code for r in requests]) == [200, 200, 200, 429, 429]
