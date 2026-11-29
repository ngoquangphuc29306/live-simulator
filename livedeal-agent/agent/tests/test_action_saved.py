"""A button press is accepted only once its effect is in the checkpoint: a restart must not lose a Stop."""
import asyncio

import pytest
from langgraph.checkpoint.memory import MemorySaver

from livedeal.console_api import ApiError
from livedeal.console_runtime import LiveConsoleRuntime
from livedeal.graph import make_serde
from livedeal.runtime import Supervisor
from tests.fakes import FakePlatform
from tests.test_runtime import make_task

STOP = {"type": "USER_STOPPED"}


async def started():
    sup = Supervisor(checkpointer=MemorySaver(serde=make_serde()))
    worker = await sup.start(make_task("t_saved"), account_id="acc", client=FakePlatform())
    await worker.wait_idle()
    return sup, worker


async def test_the_answer_comes_only_after_the_checkpoint():
    sup, worker = await started()
    gate = asyncio.Event()
    run_turn = worker.graph.ainvoke

    async def held(*args, **kwargs):
        await gate.wait()
        return await run_turn(*args, **kwargs)

    worker.graph.ainvoke = held
    saved = await sup.submit_user_action("t_saved", STOP)
    await asyncio.sleep(0.05)
    assert not saved.done()

    gate.set()
    assert await asyncio.wait_for(saved, 3) is True
    assert (await sup.get_state("t_saved"))["stopped"] is True


async def test_a_stop_that_could_not_be_written_is_reported_as_not_saved(monkeypatch):
    sup, worker = await started()

    async def broken(*args, **kwargs):
        raise RuntimeError("database down")

    worker.graph.ainvoke = broken
    worker.graph.aupdate_state = broken
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: real_sleep(0))
    saved = await sup.submit_user_action("t_saved", STOP)
    assert await asyncio.wait_for(saved, 3) is False


async def test_a_worker_that_dies_first_does_not_claim_it_saved():
    sup, worker = await started()

    async def never(*args, **kwargs):
        await asyncio.Event().wait()

    worker.graph.ainvoke = never
    saved = await sup.submit_user_action("t_saved", STOP)
    queued = await sup.submit_user_action("t_saved", STOP)
    sup._tasks["t_saved"].cancel()
    assert await asyncio.wait_for(saved, 3) is False
    assert await asyncio.wait_for(queued, 3) is False


@pytest.mark.parametrize("result", [True, False])
async def test_the_console_answers_by_what_was_saved(result):
    future = asyncio.get_running_loop().create_future()
    future.set_result(result)

    class Sup:
        async def submit_user_action(self, task_id, payload):
            return future

    runtime = LiveConsoleRuntime.__new__(LiveConsoleRuntime)
    runtime._ensure_supervisor = lambda: Sup()
    if result:
        await runtime.submit_user_action("t", STOP)
    else:
        with pytest.raises(ApiError) as refused:
            await runtime.submit_user_action("t", STOP)
        assert refused.value.status == 503


async def test_a_slow_turn_is_reported_as_still_running_not_as_lost(monkeypatch):
    """The press stays queued and will be applied, so saying it was not saved would be false."""
    monkeypatch.setattr("livedeal.console_runtime.ACTION_SAVE_TIMEOUT_S", 0.05)
    future = asyncio.get_running_loop().create_future()

    class Sup:
        async def submit_user_action(self, task_id, payload):
            return future

    runtime = LiveConsoleRuntime.__new__(LiveConsoleRuntime)
    runtime._ensure_supervisor = lambda: Sup()
    with pytest.raises(ApiError) as slow:
        await runtime.submit_user_action("t", STOP)
    assert (slow.value.status, slow.value.code) == (504, "ACTION_PENDING")
    assert not future.cancelled()
