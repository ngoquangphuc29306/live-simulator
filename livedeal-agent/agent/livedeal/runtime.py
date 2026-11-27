"""Single-inbox task runtime and Supervisor (spec 8.3, Plan B Task B7a/B7)."""
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.models import InboxItem, ShoppingTask, TaskState
from livedeal.platform_client import PlatformError

log = logging.getLogger(__name__)

TERMINAL_STATES = frozenset({TaskState.ENDED, TaskState.ORDERED, TaskState.CANCELLED})


class TaskLimitError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class TaskInbox:
    """Single serialized queue per task: SSE events, speech, timers, and user actions."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[InboxItem] = asyncio.Queue()

    async def put(self, item: InboxItem) -> None:
        await self._queue.put(item)

    def put_nowait(self, item: InboxItem) -> None:
        self._queue.put_nowait(item)

    async def get(self) -> InboxItem:
        return await self._queue.get()

    def task_done(self) -> None:
        self._queue.task_done()

    def empty(self) -> bool:
        return self._queue.empty()

    async def join(self) -> None:
        await self._queue.join()


class TaskWorker:
    """Sole caller of graph.ainvoke for one task; guarantees serialized event processing."""

    def __init__(
        self,
        task: ShoppingTask,
        graph,
        client,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.task = task
        self.graph = graph
        self.client = client
        self._now = now
        self.inbox = TaskInbox()
        self._committed_cursor: str | None = None
        self._seen_event_ids: set[str] = set()
        self._bg_tasks: list[asyncio.Task] = []
        self._stopping = False
        self._started = asyncio.Event()

    @property
    def config(self) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.task.task_id}}

    def get_committed_cursor(self) -> str | None:
        return self._committed_cursor

    async def submit_user_action(self, payload: dict[str, Any]) -> None:
        await self.inbox.put(InboxItem(kind="user", payload=payload, received_at=self._now()))

    async def _sse_producer(self, initial_cursor: str | None) -> None:
        cursor = initial_cursor
        while not self._stopping:
            try:
                async for ev in self.client.stream_events(
                    self.task.live_id,
                    cursor,
                    get_cursor=self.get_committed_cursor,
                ):
                    await self.inbox.put(InboxItem(kind="event", payload=ev, received_at=self._now()))
                    if ev.cursor is not None:
                        cursor = ev.cursor
                    if ev.type in ("LIVE_ENDED", "GRANT_REVOKED"):
                        return
                return
            except PlatformError as exc:
                if exc.code == "CURSOR_EXPIRED":
                    snap = await self.client.get_snapshot(self.task.live_id)
                    cursor = snap.cursor
                    await self.inbox.put(InboxItem(kind="snapshot", payload=snap, received_at=self._now()))
                    continue
                if exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED"):
                    await self.inbox.put(
                        InboxItem(kind="user", payload={"type": "USER_STOPPED", "reason": exc.code}, received_at=self._now())
                    )
                    return
                log.warning("SSE producer error for task %s: %s", self.task.task_id, exc)
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                log.warning("Unexpected SSE error for task %s: %s", self.task.task_id, exc)
                await asyncio.sleep(0.5)

    def _is_terminal(self, state: dict[str, Any]) -> bool:
        status = state.get("status")
        if status == TaskState.ORDERING:
            return False
        return status in TERMINAL_STATES

    async def wait_idle(self, timeout: float = 5.0) -> None:
        await asyncio.wait_for(self._started.wait(), timeout=timeout)
        await asyncio.wait_for(self.inbox.join(), timeout=timeout)

    async def run(self) -> dict[str, Any]:
        existing = await self.graph.aget_state(self.config)
        has_checkpoint = bool(existing and existing.values)
        current_state: dict[str, Any] = dict(existing.values) if has_checkpoint else initial_state(self.task)
        self._committed_cursor = current_state.get("sse_cursor")
        self._seen_event_ids = set(current_state.get("seen_event_ids") or [])

        if has_checkpoint and self._is_terminal(current_state):
            self._started.set()
            return current_state

        initial_cursor = self._committed_cursor
        if initial_cursor is None:
            snap = await self.client.get_snapshot(self.task.live_id)
            initial_cursor = snap.cursor
            await self.inbox.put(InboxItem(kind="snapshot", payload=snap, received_at=self._now()))

        sse_task = asyncio.create_task(self._sse_producer(initial_cursor))
        self._bg_tasks.append(sse_task)
        self._started.set()

        initialized = has_checkpoint
        try:
            while True:
                item = await self.inbox.get()
                try:
                    if item.kind == "event":
                        ev_id = getattr(item.payload, "event_id", None) or (
                            item.payload.get("eventId") if isinstance(item.payload, dict) else None
                        )
                        if ev_id and ev_id in self._seen_event_ids:
                            continue

                    if not initialized:
                        graph_input = {**current_state, "item": item}
                        initialized = True
                    else:
                        graph_input = {"item": item}

                    result = await self.graph.ainvoke(graph_input, self.config)
                    current_state = dict(result)
                    self._committed_cursor = current_state.get("sse_cursor")
                    self._seen_event_ids = set(current_state.get("seen_event_ids") or [])

                    if self._is_terminal(current_state):
                        return current_state
                finally:
                    self.inbox.task_done()
        finally:
            self._stopping = True
            for bg in self._bg_tasks:
                bg.cancel()
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
            self._bg_tasks.clear()


class Supervisor:
    """Manages running TaskWorkers with concurrency limits and Console-facing interface."""

    MAX_TASKS_PER_ACCOUNT = 1
    MAX_TASKS_TOTAL = 10

    def __init__(
        self,
        *,
        checkpointer=None,
        llm: Any = None,
        trace: Any = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.checkpointer = checkpointer or MemorySaver(serde=make_serde())
        self.llm = llm
        self.trace = trace
        self._now = now
        self._reader_graph = build_graph(GraphDeps(client=None, llm=llm, trace=trace, now=now), checkpointer=self.checkpointer)
        self._workers: dict[str, TaskWorker] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._account_tasks: dict[str, str] = {}

    def active_count(self) -> int:
        return len(self._workers)

    async def start(
        self,
        task: ShoppingTask,
        *,
        account_id: str,
        client,
        llm: Any = None,
        gateway: Any = None,
    ) -> TaskWorker:
        if account_id in self._account_tasks:
            raise TaskLimitError("TASK_RUNNING", "Tài khoản này đang có một task chạy.")
        if len(self._workers) >= self.MAX_TASKS_TOTAL:
            raise TaskLimitError("SYSTEM_LIMIT_EXCEEDED", "Hệ thống đã đạt giới hạn 10 task đồng thời.")

        deps = GraphDeps(
            client=client,
            llm=llm if llm is not None else self.llm,
            gateway=gateway,
            trace=self.trace,
            now=self._now,
        )
        graph = build_graph(deps, checkpointer=self.checkpointer)
        worker = TaskWorker(task, graph, client, now=self._now)
        self._workers[task.task_id] = worker
        self._account_tasks[account_id] = task.task_id

        async def _runner():
            try:
                return await worker.run()
            finally:
                self._workers.pop(task.task_id, None)
                if self._account_tasks.get(account_id) == task.task_id:
                    self._account_tasks.pop(account_id, None)
                self._tasks.pop(task.task_id, None)

        self._tasks[task.task_id] = asyncio.create_task(_runner())
        return worker

    async def submit_user_action(self, task_id: str, payload: dict[str, Any]) -> None:
        worker = self._workers.get(task_id)
        if worker is None:
            raise KeyError(f"Task {task_id} is not running")
        await worker.submit_user_action(payload)

    async def get_state(self, task_id: str) -> dict[str, Any] | None:
        graph = self._workers[task_id].graph if task_id in self._workers else self._reader_graph
        snap = await graph.aget_state({"configurable": {"thread_id": task_id}})
        if not snap or not snap.values:
            return None
        return dict(snap.values)

    async def wait(self, task_id: str, timeout: float = 5.0) -> dict[str, Any] | None:
        bg = self._tasks.get(task_id)
        if bg is not None:
            await asyncio.wait_for(bg, timeout=timeout)
        return await self.get_state(task_id)

    async def stop_all(self) -> None:
        for task_id in list(self._workers.keys()):
            try:
                await self.submit_user_action(task_id, {"type": "USER_STOPPED"})
            except KeyError:
                pass
        if self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)
