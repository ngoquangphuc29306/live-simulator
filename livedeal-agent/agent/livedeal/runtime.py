"""Single-inbox task runtime, timers, Listener wiring, AsyncPostgresSaver helper, and Supervisor (Spec 8.3, B7)."""
import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from livedeal.gateway import ToolGateway
from livedeal.graph import GraphDeps, build_graph, initial_state, make_serde
from livedeal.listener import Listener
from livedeal.models import InboxItem, SellerSpeech, ShoppingTask, TaskState, WorldModel
from livedeal.platform_client import PlatformError

log = logging.getLogger(__name__)

TERMINAL_STATES = frozenset({TaskState.ENDED, TaskState.ORDERED, TaskState.CANCELLED})


class TaskLimitError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def postgres_conninfo(database_url: str) -> str:
    """Normalizes SQLAlchemy asyncpg URLs to libpq/psycopg URLs for AsyncPostgresSaver."""
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@asynccontextmanager
async def open_postgres_checkpointer(database_url: str):
    """Async context manager yielding a configured AsyncPostgresSaver with custom Pydantic serde."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    conninfo = postgres_conninfo(database_url)
    async with AsyncPostgresSaver.from_conn_string(conninfo) as saver:
        saver.serde = make_serde()
        await saver.setup()
        yield saver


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
    """Sole caller of graph.ainvoke for one task; guarantees serialized event processing and timer restoration."""

    def __init__(
        self,
        task: ShoppingTask,
        graph,
        client,
        *,
        stt: Any = None,
        room_factory: Callable[[], Any] | None = None,
        trace: Any = None,
        order_retry_s: float = 5.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.task = task
        self.graph = graph
        self.client = client
        self.stt = stt
        self._room_factory = room_factory
        self._trace = trace
        self.order_retry_s = order_retry_s
        self._now = now

        self.inbox = TaskInbox()
        # Button presses waiting to hear that their turn reached the checkpoint, by id() of the queued item.
        self._acks: dict[int, asyncio.Future[bool]] = {}
        self._committed_cursor: str | None = None
        self._seen_event_ids: set[str] = set()
        self._bg_tasks: list[asyncio.Task] = []
        self._timers: dict[str, asyncio.Task] = {}
        self._listener_stop = asyncio.Event()
        self._stopping = False
        self._started = asyncio.Event()
        self.sse_connected: bool = False
        self.audio_status: str = "disabled" if stt is None else "waiting_live"
        self.last_sse_at: datetime | None = None
        self.last_speech_at: datetime | None = None
        self.last_speech_text: str | None = None

    def get_telemetry(self) -> dict[str, Any]:
        return {
            "watching": not self._stopping,
            "sse_connected": self.sse_connected,
            "audio_status": self.audio_status,
            "last_sse_at": self.last_sse_at.isoformat() if self.last_sse_at else None,
            "last_speech_at": self.last_speech_at.isoformat() if self.last_speech_at else None,
            "last_speech_text": self.last_speech_text,
        }

    @property
    def config(self) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.task.task_id}}

    def get_committed_cursor(self) -> str | None:
        return self._committed_cursor

    async def submit_user_action(self, payload: dict[str, Any]) -> asyncio.Future[bool]:
        """The future resolves True once the action's effect is saved, False if it was lost."""
        item = InboxItem(kind="user", payload=payload, received_at=self._now())
        saved = asyncio.get_running_loop().create_future()
        self._acks[id(item)] = saved
        await self.inbox.put(item)
        return saved

    def _ack(self, item: InboxItem, saved: bool) -> None:
        future = self._acks.pop(id(item), None)
        if future is not None and not future.done():
            future.set_result(saved)

    def fail_pending(self) -> None:
        """The worker is gone: whatever is still queued was never saved."""
        for future in self._acks.values():
            if not future.done():
                future.set_result(False)
        self._acks.clear()

    async def submit_speech(self, speech: SellerSpeech) -> None:
        self.last_speech_at = self._now()
        self.last_speech_text = speech.text
        await self.inbox.put(InboxItem(kind="speech", payload=speech, received_at=self._now()))

    def _schedule_timer(self, key: str, delay_s: float, payload: dict[str, Any]) -> None:
        if key in self._timers and not self._timers[key].done():
            return

        async def _fire():
            try:
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                self._timers.pop(key, None)
                if not self._stopping:
                    await self.inbox.put(InboxItem(kind="timer", payload=payload, received_at=self._now()))
            except asyncio.CancelledError:
                self._timers.pop(key, None)
                return

        self._timers[key] = asyncio.create_task(_fire())

    def _cancel_timer(self, key: str) -> None:
        t = self._timers.pop(key, None)
        if t is not None and not t.done():
            t.cancel()

    def _sync_timers(self, state: dict[str, Any], *, on_restart: bool = False) -> None:
        now = self._now()
        task: ShoppingTask = state["task"]

        # 1. Task deadline timer
        if task.deadline_at is not None and not state.get("stopped"):
            delay = max(0.0, (task.deadline_at - now).total_seconds())
            self._schedule_timer("deadline", delay, {"type": "TASK_DEADLINE"})
        else:
            self._cancel_timer("deadline")

        # 2. Question timeout timers (recreated from asked_at on restart)
        active_q_keys: set[str] = set()
        for q in state.get("questions") or []:
            if q.status == "waiting":
                k = f"question:{q.question_id}"
                active_q_keys.add(k)
                due = q.asked_at + timedelta(seconds=task.limits.reply_timeout_s)
                delay = max(0.0, (due - now).total_seconds())
                self._schedule_timer(k, delay, {"type": "QUESTION_TIMEOUT", "question_id": q.question_id})
        for k in list(self._timers.keys()):
            if k.startswith("question:") and k not in active_q_keys:
                self._cancel_timer(k)

        # 3. Confirm card timeout timer (recreated from card.expires_at on restart)
        card = state.get("card")
        active_card_key: str | None = None
        if card is not None:
            active_card_key = f"confirm:{card.card_id}"
            delay = max(0.0, (card.expires_at - now).total_seconds())
            self._schedule_timer(active_card_key, delay, {"type": "CONFIRM_TIMEOUT", "card_id": card.card_id})
        for k in list(self._timers.keys()):
            if k.startswith("confirm:") and k != active_card_key:
                self._cancel_timer(k)

        # 4. Order reconciliation/retry timer when ORDERING
        if state.get("status") == TaskState.ORDERING or state.get("pending_order") is not None:
            delay = 0.0 if on_restart else self.order_retry_s
            self._schedule_timer("order_retry", delay, {"type": "ORDER_RETRY"})
        else:
            self._cancel_timer("order_retry")

    async def _sse_producer(self, initial_cursor: str | None) -> None:
        cursor = initial_cursor
        while not self._stopping:
            try:
                self.sse_connected = True
                async for ev in self.client.stream_events(
                    self.task.live_id,
                    cursor,
                    get_cursor=self.get_committed_cursor,
                ):
                    self.last_sse_at = self._now()
                    await self.inbox.put(InboxItem(kind="event", payload=ev, received_at=self._now()))
                    if ev.cursor is not None:
                        cursor = ev.cursor
                    if ev.type in ("LIVE_ENDED", "GRANT_REVOKED"):
                        self.sse_connected = False
                        return
                self.sse_connected = False
                return
            except PlatformError as exc:
                self.sse_connected = False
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
                self.sse_connected = False
                return
            except Exception as exc:
                self.sse_connected = False
                log.warning("Unexpected SSE error for task %s: %s", self.task.task_id, exc)
                await asyncio.sleep(0.5)

    def _on_audio_status(self, status: str) -> None:
        self.audio_status = status

    async def _listener_producer(self, listen_started_at: datetime | None) -> None:
        listener = Listener(
            self.client,
            self.stt,
            self.submit_speech,
            max_listen_minutes=self.task.limits.max_listen_minutes,
            room_factory=self._room_factory,
            trace=self._trace,
            task_id=self.task.task_id,
            on_status=self._on_audio_status,
            now=self._now,
        )
        await listener.run(
            self.task.live_id,
            stop_event=self._listener_stop,
            listen_started_at=listen_started_at,
        )

    async def _invoke(self, item: InboxItem, graph_input: dict[str, Any]) -> dict[str, Any] | None:
        """One turn; None when it failed. A stop is retried in place, ahead of everything queued after it."""
        tries = 4 if self._is_stop_signal(item) else 1
        for attempt in range(tries):
            try:
                return await self.graph.ainvoke(graph_input, self.config)
            except Exception as exc:
                log.exception("Task %s: turn failed on %s item", self.task.task_id, item.kind)
                if self._trace is not None:
                    try:
                        await self._trace.log(self.task.task_id, "runtime", "TURN_ERROR", [],
                                              {"kind": item.kind, "error": str(exc)[:300]}, None)
                    except Exception:
                        pass
                if attempt + 1 < tries:
                    await asyncio.sleep(0.5 * 2 ** attempt)
        return None

    async def _save_stopped(self, state: dict[str, Any]) -> bool:
        values: dict[str, Any] = {"stopped": True}
        if state.get("pending_order") is None:
            values["status"] = TaskState.ENDED
        try:
            await self.graph.aupdate_state(self.config, values, as_node="act")
        except Exception:
            log.exception("Task %s: could not save the stop", self.task.task_id)
            return False
        return True

    @staticmethod
    def _is_stop_signal(item: InboxItem) -> bool:
        """Items that end the task and are never sent again if dropped."""
        if item.kind == "user":
            return (item.payload or {}).get("type") == "USER_STOPPED"
        return item.kind == "event" and getattr(item.payload, "type", None) in ("LIVE_ENDED", "GRANT_REVOKED")

    def _is_terminal(self, state: dict[str, Any]) -> bool:
        status = state.get("status")
        if status == TaskState.ORDERING or state.get("pending_order") is not None:
            return False
        return status in TERMINAL_STATES

    async def wait_idle(self, timeout: float = 5.0) -> None:
        await asyncio.wait_for(self._started.wait(), timeout=timeout)
        await asyncio.wait_for(self.inbox.join(), timeout=timeout)

    async def run(self) -> dict[str, Any]:
        existing = await self.graph.aget_state(self.config)
        has_checkpoint = bool(existing and existing.values)
        current_state: dict[str, Any] = dict(existing.values) if has_checkpoint else initial_state(self.task)
        if not has_checkpoint and current_state.get("listen_started_at") is None:
            current_state["listen_started_at"] = self._now()

        self._committed_cursor = current_state.get("sse_cursor")
        self._seen_event_ids = set(current_state.get("seen_event_ids") or [])

        if has_checkpoint and self._is_terminal(current_state):
            self._started.set()
            return current_state

        # Enqueue SNAPSHOT before starting producers when starting fresh
        initial_cursor = self._committed_cursor
        initial_live_status = (current_state.get("world") or WorldModel()).live_status if has_checkpoint else "live"
        if initial_cursor is None:
            snap = await self.client.get_snapshot(self.task.live_id)
            initial_cursor = snap.cursor
            initial_live_status = snap.live.status
            await self.inbox.put(InboxItem(kind="snapshot", payload=snap, received_at=self._now()))

        # Restore / schedule timers from state (including immediate ORDER_RETRY on restart while ORDERING)
        self._sync_timers(current_state, on_restart=has_checkpoint)

        # Start SSE producer (unless already stopped and only reconciling an in-flight order).
        # For scheduled lives, wait for LIVE_STARTED before starting LiveKit audio listening.
        listener_started = False
        if not current_state.get("stopped"):
            sse_task = asyncio.create_task(self._sse_producer(initial_cursor))
            self._bg_tasks.append(sse_task)

            if self.stt is not None and initial_live_status == "live":
                listen_task = asyncio.create_task(
                    self._listener_producer(current_state.get("listen_started_at"))
                )
                self._bg_tasks.append(listen_task)
                listener_started = True

        self._started.set()

        initialized = has_checkpoint
        failures = 0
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

                    result = await self._invoke(item, graph_input)
                    if result is None:
                        # Carry on from the last saved state; timers (ORDER_RETRY above all) keep running.
                        saved = await self.graph.aget_state(self.config)
                        if saved and saved.values:
                            current_state = dict(saved.values)
                            self._sync_timers(current_state)
                        else:
                            initialized = False
                        if self._is_stop_signal(item):
                            # The stop could not run: save it as stopped so recovery does not resume the task.
                            self._ack(item, await self._save_stopped(current_state))
                            if current_state.get("pending_order") is None:
                                return current_state
                            # An order is in flight: stay to reconcile it (stopped, so never resent).
                            current_state = {**current_state, "stopped": True}
                            self._listener_stop.set()
                            self._sync_timers(current_state)
                            continue
                        self._ack(item, False)
                        failures += 1
                        # An overdue timer is rescheduled at once; pause so a turn that always fails cannot spin.
                        await asyncio.sleep(min(5.0, 0.5 * 2 ** (failures - 1)))
                        continue
                    self._ack(item, True)
                    failures = 0
                    current_state = dict(result)
                    self._committed_cursor = current_state.get("sse_cursor")
                    self._seen_event_ids = set(current_state.get("seen_event_ids") or [])

                    if current_state.get("stopped"):
                        self._listener_stop.set()
                    elif (
                        not listener_started
                        and self.stt is not None
                        and (current_state.get("world") or WorldModel()).live_status == "live"
                    ):
                        listen_task = asyncio.create_task(
                            self._listener_producer(current_state.get("listen_started_at") or self._now())
                        )
                        self._bg_tasks.append(listen_task)
                        listener_started = True

                    self._sync_timers(current_state)

                    if self._is_terminal(current_state):
                        return current_state
                finally:
                    self.inbox.task_done()
        finally:
            self._stopping = True
            self._listener_stop.set()
            for t in list(self._timers.values()):
                t.cancel()
            for bg in self._bg_tasks:
                bg.cancel()
            await asyncio.gather(*self._bg_tasks, *self._timers.values(), return_exceptions=True)
            self._bg_tasks.clear()
            self._timers.clear()


class Supervisor:
    """Manages running TaskWorkers with concurrency limits (1/account, 10 total) and Console interface."""

    MAX_TASKS_PER_ACCOUNT = 1
    MAX_TASKS_TOTAL = 10

    def __init__(
        self,
        *,
        checkpointer=None,
        llm: Any = None,
        trace: Any = None,
        speech_needs_confirm: bool | None = None,
        order_retry_s: float = 5.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.checkpointer = checkpointer or MemorySaver(serde=make_serde())
        self.llm = llm
        self.trace = trace
        self.speech_needs_confirm = speech_needs_confirm
        self.order_retry_s = order_retry_s
        self._now = now
        self._reader_graph = build_graph(
            GraphDeps(client=None, llm=llm, trace=trace, now=now, speech_needs_confirm=speech_needs_confirm),
            checkpointer=self.checkpointer,
        )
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
        gateway: ToolGateway | None = None,
        stt: Any = None,
        room_factory: Callable[[], Any] | None = None,
        grant_scopes: set[str] | None = None,
        order_retry_s: float | None = None,
    ) -> TaskWorker:
        if account_id in self._account_tasks:
            raise TaskLimitError("TASK_RUNNING", "Tài khoản này đang có một task chạy.")
        if len(self._workers) >= self.MAX_TASKS_TOTAL:
            raise TaskLimitError("SYSTEM_LIMIT_EXCEEDED", "Hệ thống đã đạt giới hạn 10 task đồng thời.")

        effective_llm = llm if llm is not None else self.llm
        effective_gw = gateway or ToolGateway(client, llm=effective_llm, trace=self.trace, now=self._now)
        deps = GraphDeps(
            client=client,
            llm=effective_llm,
            gateway=effective_gw,
            trace=self.trace,
            now=self._now,
            speech_needs_confirm=self.speech_needs_confirm,
            grant_scopes=grant_scopes,
        )
        graph = build_graph(deps, checkpointer=self.checkpointer)
        worker = TaskWorker(
            task,
            graph,
            client,
            stt=stt,
            room_factory=room_factory,
            trace=self.trace,
            order_retry_s=self.order_retry_s if order_retry_s is None else order_retry_s,
            now=self._now,
        )
        self._workers[task.task_id] = worker
        self._account_tasks[account_id] = task.task_id

        async def _runner():
            try:
                return await worker.run()
            finally:
                worker.fail_pending()
                self._workers.pop(task.task_id, None)
                if self._account_tasks.get(account_id) == task.task_id:
                    self._account_tasks.pop(account_id, None)
                self._tasks.pop(task.task_id, None)

        self._tasks[task.task_id] = asyncio.create_task(_runner())
        return worker

    async def submit_user_action(self, task_id: str, payload: dict[str, Any]) -> asyncio.Future[bool]:
        worker = self._workers.get(task_id)
        if worker is None:
            raise KeyError(f"Task {task_id} is not running")
        return await worker.submit_user_action(payload)

    async def submit_speech(self, task_id: str, speech: SellerSpeech) -> None:
        worker = self._workers.get(task_id)
        if worker is None:
            raise KeyError(f"Task {task_id} is not running")
        await worker.submit_speech(speech)

    def get_telemetry(self, task_id: str) -> dict[str, Any] | None:
        worker = self._workers.get(task_id)
        return worker.get_telemetry() if worker is not None else None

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

    async def recover(
        self,
        tasks: list[tuple[ShoppingTask, str, Any]],
        *,
        stt_factory: Callable[[ShoppingTask], Any] | None = None,
    ) -> list[TaskWorker]:
        """Restores unfinished tasks on app startup using their persisted checkpoints."""
        restored: list[TaskWorker] = []
        for task, account_id, client in tasks:
            state = await self.get_state(task.task_id)
            if state is not None and state.get("status") in TERMINAL_STATES and not state.get("pending_order"):
                continue
            worker = await self.start(
                task,
                account_id=account_id,
                client=client,
                stt=stt_factory(task) if stt_factory else None,
            )
            restored.append(worker)
        return restored

    async def stop_all(self) -> None:
        """Process shutdown: cancel workers but keep their checkpoints, so startup recovery resumes them.

        Not USER_STOPPED: that would end every task on each deploy. An order in flight is safe because
        prepare_order saves pending_order before send_order, and recovery reconciles it by operation id.
        """
        # Actions already accepted (a Stop the user pressed) reach a checkpoint first, within a bound.
        await asyncio.gather(*(asyncio.wait_for(w.inbox.join(), timeout=3) for w in self._workers.values()),
                             return_exceptions=True)
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
