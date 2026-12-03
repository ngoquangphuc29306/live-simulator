"""Single-inbox task runtime, shared per-live audio hub, timers, Listener wiring, AsyncPostgresSaver helper, and Supervisor (Spec 8.3, B7)."""
import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver

from livedeal.config import Settings
from livedeal.gateway import ToolGateway
from livedeal.graph import BACKLOG_RECHECK_S, GraphDeps, build_graph, initial_state, make_serde
from livedeal.listener import AudioProgress, Listener
from livedeal.models import InboxItem, SellerSpeech, ShoppingTask, TaskState, WorldModel
from livedeal.platform_client import PlatformError
from livedeal.stt import stt_prompt

log = logging.getLogger(__name__)

TERMINAL_STATES = frozenset({TaskState.ENDED, TaskState.ORDERED, TaskState.CANCELLED})


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _is_auth_error(exc: PlatformError) -> bool:
    return exc.status in (401, 403) or exc.code in (
        "GRANT_REVOKED",
        "GRANT_EXPIRED",
        "GRANT_INVALID",
        "SCOPE_MISSING",
        "FORBIDDEN",
    )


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

    def pending(self) -> int:
        return self._queue.qsize()

    async def join(self) -> None:
        await self._queue.join()


@dataclass
class _AudioSubscriber:
    task_id: str
    client: Any
    stt: Any
    room_factory: Callable[[], Any] | None
    on_speech: Callable[[SellerSpeech], Awaitable[None]]
    on_status: Callable[[str], None]
    prompt_provider: Callable[[], str | None]
    trace: Any
    listen_started_at: datetime
    max_listen_minutes: int
    segment_queue_max: int
    stt_timeout_s: float
    authorized: bool = False
    authorized_until: datetime | None = None
    initial_token: Any = None
    auth_retry_task: asyncio.Task | None = None
    emitted: dict[int, datetime] = field(default_factory=dict)
    emitted_epoch: str | None = None
    cap_reached: bool = False


class _SharedListenerHandle:
    """Per-task Listener view backed by a shared per-live Listener, isolating emitted watermarks per subscriber."""

    def __init__(self, channel: "_SharedLiveChannel", sub: _AudioSubscriber) -> None:
        self._channel = channel
        self._sub = sub

    def progress(self) -> AudioProgress:
        if self._channel.listener is None:
            return AudioProgress(
                epoch="",
                listening=False,
                heard_until=None,
                vad_open_since=None,
                pending={},
                emitted={},
                gaps=0,
            )
        base = self._channel.listener.progress()
        sub_emitted = dict(self._sub.emitted) if self._sub.emitted_epoch == base.epoch else {}
        return AudioProgress(
            epoch=base.epoch,
            listening=base.listening,
            heard_until=base.heard_until,
            vad_open_since=base.vad_open_since,
            pending=base.pending,
            emitted=sub_emitted,
            gaps=base.gaps,
        )

    def mark_applied(self, epoch: str, seq: int) -> None:
        if self._sub.emitted_epoch != epoch:
            return
        for k in [k for k in self._sub.emitted if k <= seq]:
            self._sub.emitted.pop(k, None)


class _SharedMediaClient:
    """Fetches LiveKit media tokens using any authorized subscriber's grant, failing over on 401/403."""

    def __init__(self, channel: "_SharedLiveChannel") -> None:
        self._channel = channel

    async def get_media_token(self, live_id: str):
        last_auth_err: PlatformError | None = None
        now = _utc(self._channel._now())
        for sub in list(self._channel.subscribers.values()):
            if not sub.authorized:
                continue
            if self._channel._is_sub_expired(sub):
                await self._channel._expire_subscriber(sub)
                continue
            if sub.initial_token is not None:
                cached = sub.initial_token
                sub.initial_token = None
                cached_exp = getattr(cached, "expires_at", None)
                if cached_exp is None or now < _utc(cached_exp):
                    return cached
            try:
                tok = await sub.client.get_media_token(live_id)
                sub.authorized_until = getattr(tok, "expires_at", None)
                return tok
            except PlatformError as exc:
                if _is_auth_error(exc):
                    last_auth_err = exc
                    await self._channel._drop_auth_failed_subscriber(sub, exc.code)
                    continue
                raise
        if last_auth_err is not None:
            raise last_auth_err
        raise PlatformError("NO_SUBSCRIBERS", 401)


class _FanoutStt:
    """Delegates STT transcription once per shared utterance to the first authorized subscriber's STT backend."""

    def __init__(self, channel: "_SharedLiveChannel") -> None:
        self._channel = channel

    async def transcribe(self, pcm: bytes, sample_rate: int, *, prompt: str | None = None) -> str:
        sub = next((s for s in self._channel.subscribers.values() if s.authorized and s.stt is not None), None)
        if sub is None or sub.stt is None:
            return ""
        if prompt is not None:
            try:
                return await sub.stt.transcribe(pcm, sample_rate, prompt=prompt)
            except TypeError:
                pass
        return await sub.stt.transcribe(pcm, sample_rate)


class _FanoutTrace:
    """Mirrors shared listener trace events onto every authorized subscribed task's trace log."""

    def __init__(self, channel: "_SharedLiveChannel") -> None:
        self._channel = channel

    async def log(self, _task_id: str, node: str, reason_code: str, evidence: list[str], data: dict[str, Any], latency_ms: int | None) -> None:
        for sub in list(self._channel.subscribers.values()):
            if sub.authorized and sub.trace is not None:
                try:
                    await sub.trace.log(sub.task_id, node, reason_code, evidence, data, latency_ms)
                except Exception:
                    pass


class _SharedLiveChannel:
    """Single LiveKit Listener + STT pipeline per live_id fanning out SellerSpeech to all active subscribers."""

    def __init__(self, hub: "LiveAudioHub", live_id: str, now: Callable[[], datetime]) -> None:
        self._hub = hub
        self.live_id = live_id
        self._now = now
        self.subscribers: dict[str, _AudioSubscriber] = {}
        self.stop_event = asyncio.Event()
        self.listener: Listener | None = None
        self.runner_task: asyncio.Task | None = None
        self.last_status: str = "connecting"

    def _is_sub_expired(self, sub: _AudioSubscriber) -> bool:
        return (self._now() - sub.listen_started_at).total_seconds() >= sub.max_listen_minutes * 60

    async def _expire_subscriber(self, sub: _AudioSubscriber) -> None:
        if sub.cap_reached:
            return
        sub.cap_reached = True
        sub.authorized = False
        if sub.auth_retry_task is not None and not sub.auth_retry_task.done():
            sub.auth_retry_task.cancel()
        self.subscribers.pop(sub.task_id, None)
        try:
            sub.on_status("stopped")
        except Exception:
            pass
        if sub.trace is not None:
            try:
                await sub.trace.log(sub.task_id, "listener", "LISTEN_CAP_REACHED", [], {"max_listen_minutes": sub.max_listen_minutes}, None)
            except Exception:
                pass
        if not self.subscribers:
            self.stop_event.set()

    async def _drop_auth_failed_subscriber(self, sub: _AudioSubscriber, code: str) -> None:
        sub.authorized = False
        if sub.auth_retry_task is not None and not sub.auth_retry_task.done():
            sub.auth_retry_task.cancel()
        self.subscribers.pop(sub.task_id, None)
        try:
            sub.on_status("stopped")
        except Exception:
            pass
        if sub.trace is not None:
            try:
                await sub.trace.log(sub.task_id, "listener", "LISTENER_STOPPED_AUTH", [], {"code": code}, None)
            except Exception:
                pass
        if not self.subscribers:
            self.stop_event.set()

    async def _reverify_subscriber(self, sub: _AudioSubscriber) -> bool:
        """Re-validates a subscriber's listen permission when its cached MediaToken expires."""
        try:
            fresh = await sub.client.get_media_token(self.live_id)
        except PlatformError as exc:
            if _is_auth_error(exc):
                await self._drop_auth_failed_subscriber(sub, exc.code)
                return False
            # Transient error: fail-closed (skip delivering transcript until re-verified)
            return False
        except Exception:
            return False
        sub.authorized = True
        sub.authorized_until = getattr(fresh, "expires_at", None)
        sub.initial_token = fresh
        return True

    def _merged_prompt(self) -> str | None:
        for sub in list(self.subscribers.values()):
            if not sub.authorized:
                continue
            try:
                p = sub.prompt_provider()
            except Exception:
                p = None
            if p:
                return p
        return None

    def _on_status(self, status: str) -> None:
        self.last_status = status
        for sub in list(self.subscribers.values()):
            if not sub.authorized:
                continue
            try:
                sub.on_status(status)
            except Exception:
                pass

    async def _on_speech(self, speech: SellerSpeech) -> None:
        now_utc = _utc(self._now())
        for sub in list(self.subscribers.values()):
            if not sub.authorized:
                continue
            if self._is_sub_expired(sub):
                await self._expire_subscriber(sub)
                continue
            if sub.authorized_until is not None and now_utc >= _utc(sub.authorized_until):
                if not await self._reverify_subscriber(sub):
                    continue
            if speech.epoch is not None and speech.seq is not None:
                if sub.emitted_epoch != speech.epoch:
                    sub.emitted.clear()
                    sub.emitted_epoch = speech.epoch
                sub.emitted[speech.seq] = speech.started_at
            try:
                await sub.on_speech(speech)
            except Exception:
                log.warning("Shared audio fan-out failed for task %s on live %s", sub.task_id, self.live_id)
        # Clear internal Listener._emitted after per-subscriber tracking to keep memory bounded.
        if self.listener is not None:
            self.listener._emitted.clear()

    def ensure_started(self, first_sub: _AudioSubscriber, *, resume_gap_from: datetime | None = None) -> None:
        if self.runner_task is not None and not self.runner_task.done():
            return
        self.stop_event = asyncio.Event()
        self.listener = Listener(
            _SharedMediaClient(self),
            _FanoutStt(self),
            self._on_speech,
            max_listen_minutes=10**6,  # enforced per-subscriber so newer tasks outlive older caps
            segment_queue_max=first_sub.segment_queue_max,
            stt_timeout_s=first_sub.stt_timeout_s,
            prompt_provider=self._merged_prompt,
            room_factory=first_sub.room_factory,
            trace=_FanoutTrace(self),
            task_id=self.live_id,
            on_status=self._on_status,
            now=self._now,
        )

        async def _run_channel() -> None:
            assert self.listener is not None
            try:
                await self.listener.run(
                    self.live_id,
                    stop_event=self.stop_event,
                    listen_started_at=first_sub.listen_started_at,
                    resume_gap_from=resume_gap_from,
                )
            finally:
                if not self.subscribers:
                    self._hub._channels.pop(self.live_id, None)

        self.runner_task = asyncio.create_task(_run_channel())

    async def stop(self) -> None:
        self.stop_event.set()
        task = self.runner_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.runner_task = None


class LiveAudioHub:
    """Shares one LiveKit Listener + STT pipeline per live_id across all concurrent TaskWorkers."""

    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._now = now
        self._channels: dict[str, _SharedLiveChannel] = {}

    def active_live_count(self) -> int:
        return len(self._channels)

    def subscriber_count(self, live_id: str) -> int:
        ch = self._channels.get(live_id)
        return len(ch.subscribers) if ch is not None else 0

    async def subscribe(
        self,
        *,
        live_id: str,
        task_id: str,
        client: Any,
        stt: Any,
        room_factory: Callable[[], Any] | None,
        on_speech: Callable[[SellerSpeech], Awaitable[None]],
        on_status: Callable[[str], None],
        prompt_provider: Callable[[], str | None],
        trace: Any,
        listen_started_at: datetime,
        max_listen_minutes: int,
        segment_queue_max: int,
        stt_timeout_s: float,
        resume_gap_from: datetime | None = None,
    ) -> _SharedListenerHandle:
        sub = _AudioSubscriber(
            task_id=task_id,
            client=client,
            stt=stt,
            room_factory=room_factory,
            on_speech=on_speech,
            on_status=on_status,
            prompt_provider=prompt_provider,
            trace=trace,
            listen_started_at=listen_started_at,
            max_listen_minutes=max_listen_minutes,
            segment_queue_max=segment_queue_max,
            stt_timeout_s=stt_timeout_s,
        )

        # Verify listen permission for EVERY subscriber BEFORE enabling transcript delivery,
        # even when joining an already-active shared LiveKit room / STT pipeline.
        try:
            tok = await client.get_media_token(live_id)
            sub.authorized = True
            sub.authorized_until = getattr(tok, "expires_at", None)
            sub.initial_token = tok
        except PlatformError as exc:
            if _is_auth_error(exc):
                try:
                    sub.on_status("stopped")
                except Exception:
                    pass
                if trace is not None:
                    try:
                        await trace.log(task_id, "listener", "LISTENER_STOPPED_AUTH", [], {"code": exc.code}, None)
                    except Exception:
                        pass
                # Return a detached handle without adding sub or disrupting existing authorized subscribers
                existing_ch = self._channels.get(live_id)
                return _SharedListenerHandle(existing_ch or _SharedLiveChannel(self, live_id, self._now), sub)
            # Transient error (e.g. LIVE_NOT_STARTED / 5xx): keep sub.authorized=False (fail-closed)
            # and retry authorization in the background without delivering unauthorized transcripts.
        except Exception:
            pass

        ch = self._channels.get(live_id)
        joining_existing = ch is not None and ch.runner_task is not None and not ch.runner_task.done()
        if ch is None:
            ch = _SharedLiveChannel(self, live_id, self._now)
            self._channels[live_id] = ch

        ch.subscribers[task_id] = sub
        handle = _SharedListenerHandle(ch, sub)

        if not sub.authorized:
            async def _retry_sub_auth() -> None:
                while task_id in ch.subscribers and not ch.stop_event.is_set():
                    await asyncio.sleep(0.5)
                    if task_id not in ch.subscribers:
                        return
                    try:
                        fresh = await sub.client.get_media_token(live_id)
                    except PlatformError as exc:
                        if _is_auth_error(exc):
                            await ch._drop_auth_failed_subscriber(sub, exc.code)
                            return
                        continue
                    except asyncio.CancelledError:
                        return
                    except Exception:
                        continue
                    sub.authorized = True
                    sub.authorized_until = getattr(fresh, "expires_at", None)
                    sub.initial_token = fresh
                    if ch.runner_task is None or ch.runner_task.done():
                        ch.ensure_started(sub, resume_gap_from=resume_gap_from)
                    else:
                        try:
                            sub.on_status(ch.last_status)
                        except Exception:
                            pass
                    return

            sub.auth_retry_task = asyncio.create_task(_retry_sub_auth())
            return handle

        if not joining_existing:
            ch.ensure_started(sub, resume_gap_from=resume_gap_from)
        else:
            try:
                sub.on_status(ch.last_status)
            except Exception:
                pass
            if resume_gap_from is not None:
                gap_end = max(_utc(resume_gap_from), _utc(self._now()))
                gap_speech = SellerSpeech(
                    speech_id=f"g_{uuid.uuid4().hex[:8]}",
                    text="",
                    started_at=resume_gap_from,
                    ended_at=gap_end,
                    epoch=ch.listener.epoch if ch.listener is not None else None,
                    seq=0,
                    gap=True,
                    gap_reason="RESTART",
                )
                try:
                    await sub.on_speech(gap_speech)
                except Exception:
                    pass
        return handle

    async def unsubscribe(self, live_id: str, task_id: str) -> None:
        ch = self._channels.get(live_id)
        if ch is None:
            return
        removed = ch.subscribers.pop(task_id, None)
        if removed is not None and removed.auth_retry_task is not None and not removed.auth_retry_task.done():
            removed.auth_retry_task.cancel()
        if not ch.subscribers:
            self._channels.pop(live_id, None)
            await ch.stop()

    async def stop_all(self) -> None:
        channels = list(self._channels.values())
        self._channels.clear()
        for ch in channels:
            for s in list(ch.subscribers.values()):
                if s.auth_retry_task is not None and not s.auth_retry_task.done():
                    s.auth_retry_task.cancel()
            ch.subscribers.clear()
            await ch.stop()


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
        audio_hub: LiveAudioHub | None = None,
        trace: Any = None,
        order_retry_s: float = 5.0,
        segment_queue_max: int | None = None,
        stt_timeout_s: float | None = None,
        dialogue_mode: str = "legacy",
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        settings = Settings()
        self.task = task
        self.graph = graph
        self.client = client
        self.stt = stt
        self._room_factory = room_factory
        self._audio_hub = audio_hub
        self._trace = trace
        self.order_retry_s = order_retry_s
        self._segment_queue_max = settings.segment_queue_max if segment_queue_max is None else segment_queue_max
        self._stt_timeout_s = settings.stt_timeout_s if stt_timeout_s is None else stt_timeout_s
        self.dialogue_mode = dialogue_mode
        self._now = now

        self.inbox = TaskInbox()
        # Button presses waiting to hear that their turn reached the checkpoint, by id() of the queued item.
        self._acks: dict[int, asyncio.Future[bool]] = {}
        self._committed_cursor: str | None = None
        self._seen_event_ids: set[str] = set()
        self._bg_tasks: list[asyncio.Task] = []
        self._timers: dict[str, asyncio.Task] = {}
        self._timer_deadlines: dict[str, datetime | None] = {}
        self._listener: Listener | _SharedListenerHandle | None = None
        self._last_state: dict[str, Any] = {}
        self._listener_stop = asyncio.Event()
        self._stopping = False
        self._started = asyncio.Event()
        self.sse_connected: bool = False
        self.audio_status: str = "disabled" if stt is None else "waiting_live"
        self.last_sse_at: datetime | None = None
        self.last_speech_at: datetime | None = None
        self.last_speech_text: str | None = None

    def audio_pending(self, state: dict[str, Any], *, include_open_segment: bool = True) -> bool:
        if self._listener is None:
            return False
        progress = self._listener.progress()
        if (include_open_segment and progress.vad_open_since is not None) or progress.pending:
            return True
        applied = state.get("speech_applied") or {}
        seq = int(applied.get("seq") or 0) if applied.get("epoch") == progress.epoch else 0
        return any(emitted > seq for emitted in progress.emitted)

    def audio_watermark(self, state: dict[str, Any]) -> datetime | None:
        if self._listener is None:
            return None
        prog = self._listener.progress()
        if prog.heard_until is None:
            return None
        candidates: list[datetime] = [prog.heard_until]
        if prog.vad_open_since is not None:
            candidates.append(prog.vad_open_since)
        if prog.pending:
            candidates.append(min(prog.pending.values()))
        applied = state.get("speech_applied") if isinstance(state, dict) else None
        applied_seq = (
            int(applied["seq"])
            if isinstance(applied, dict)
            and applied.get("epoch") == prog.epoch
            and applied.get("seq") is not None
            else 0
        )
        unapplied = [ts for seq, ts in prog.emitted.items() if seq > applied_seq]
        if unapplied:
            candidates.append(min(unapplied))
        return min(candidates)

    def get_telemetry(self) -> dict[str, Any]:
        prog = self._listener.progress() if self._listener is not None else None
        w = self.audio_watermark(self._last_state)
        lag_s: float | None = None
        if w is not None:
            now = self._now()
            w_utc = w if w.tzinfo is not None else w.replace(tzinfo=UTC)
            now_utc = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
            lag_s = max(0.0, (now_utc - w_utc).total_seconds())
        return {
            "watching": not self._stopping,
            "sse_connected": self.sse_connected,
            "audio_status": self.audio_status,
            "last_sse_at": self.last_sse_at.isoformat() if self.last_sse_at else None,
            "last_speech_at": self.last_speech_at.isoformat() if self.last_speech_at else None,
            "last_speech_text": self.last_speech_text,
            "audio_watermark_lag_s": lag_s,
            "stt_pending": len(prog.pending) if prog is not None else 0,
            "gaps": prog.gaps if prog is not None else 0,
            "llm_budget": self._last_state.get("llm_budget"),
        }

    @property
    def config(self) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": self.task.task_id},
            "metadata": {
                "thread_id": self.task.task_id,
                "live_id": self.task.live_id,
                "dialogue_mode": self.dialogue_mode,
                "close_mode": self.task.close_mode,
            },
            "tags": [f"mode:{self.dialogue_mode}", f"close:{self.task.close_mode}"],
        }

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

    def _schedule_timer(
        self,
        key: str,
        delay_s: float,
        payload: dict[str, Any],
        *,
        due_at: datetime | None = None,
    ) -> None:
        if key in self._timers and not self._timers[key].done():
            if due_at is not None and self._timer_deadlines.get(key) != due_at:
                self._cancel_timer(key)
            else:
                return

        self._timer_deadlines[key] = due_at

        async def _fire():
            me = asyncio.current_task()
            try:
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
                if self._timers.get(key) is me:
                    self._timers.pop(key, None)
                    self._timer_deadlines.pop(key, None)
                if not self._stopping:
                    await self.inbox.put(InboxItem(kind="timer", payload=payload, received_at=self._now()))
            except asyncio.CancelledError:
                if self._timers.get(key) is me:
                    self._timers.pop(key, None)
                    self._timer_deadlines.pop(key, None)
                return

        self._timers[key] = asyncio.create_task(_fire())

    def _cancel_timer(self, key: str) -> None:
        self._timer_deadlines.pop(key, None)
        t = self._timers.pop(key, None)
        if t is not None and not t.done():
            t.cancel()

    def _sync_timers(self, state: dict[str, Any], *, on_restart: bool = False) -> None:
        now = self._now()
        task: ShoppingTask = state["task"]

        # 1. Task deadline timer
        if task.deadline_at is not None and not state.get("stopped"):
            delay = max(0.0, (task.deadline_at - now).total_seconds())
            self._schedule_timer("deadline", delay, {"type": "TASK_DEADLINE"}, due_at=task.deadline_at)
        else:
            self._cancel_timer("deadline")

        buyer_q = state.get("user_question") or {}
        if buyer_q.get("expires_at"):
            due = datetime.fromisoformat(buyer_q["expires_at"])
            self._schedule_timer("buyer_reply", max(0, (due - now).total_seconds()),
                                 {"type": "BUYER_REPLY_TIMEOUT", "question_id": buyer_q["question_id"]}, due_at=due)
        else:
            self._cancel_timer("buyer_reply")

        # 2. Question timeout timers (uses Question.deadline so wait_request extensions reschedule cleanly)
        active_q_keys: set[str] = set()
        for q in state.get("questions") or []:
            if q.status == "waiting":
                k = f"question:{q.question_id}"
                active_q_keys.add(k)
                due = q.deadline(task.limits.reply_timeout_s)
                delay = max(0.0, (due - now).total_seconds())
                self._schedule_timer(k, delay, {"type": "QUESTION_TIMEOUT", "question_id": q.question_id}, due_at=due)
        for k in list(self._timers.keys()):
            if k.startswith("question:") and k not in active_q_keys:
                self._cancel_timer(k)

        # 3. Confirm card timeout timer (recreated from card.expires_at on restart)
        card = state.get("card")
        active_card_key: str | None = None
        if card is not None:
            active_card_key = f"confirm:{card.card_id}"
            delay = max(0.0, (card.expires_at - now).total_seconds())
            self._schedule_timer(active_card_key, delay, {"type": "CONFIRM_TIMEOUT", "card_id": card.card_id}, due_at=card.expires_at)
        for k in list(self._timers.keys()):
            if k.startswith("confirm:") and k != active_card_key:
                self._cancel_timer(k)

        # 4. Order reconciliation/retry timer when ORDERING (distinct key from MoMo PENDING expiry timer so
        # transitioning PENDING -> PAID + transient 503 never stays shadowed behind the 5-minute payment expiry timer!)
        pending_order = state.get("pending_order")
        if state.get("status") == TaskState.ORDERING or pending_order is not None:
            payment_info = (pending_order or {}).get("payment") if isinstance(pending_order, dict) else None
            if (
                isinstance(pending_order, dict)
                and not state.get("stopped")
                and pending_order.get("payment_method") == "MoMo"
                and isinstance(payment_info, dict)
                and payment_info.get("status") == "PENDING"
                and payment_info.get("expires_at")
            ):
                self._cancel_timer("order_retry")
                try:
                    exp_dt = _utc(datetime.fromisoformat(str(payment_info["expires_at"])))
                    delay = max(0.0, (exp_dt - _utc(now)).total_seconds())
                    self._schedule_timer("order_payment_expiry", delay, {"type": "ORDER_RETRY"}, due_at=exp_dt)
                except ValueError:
                    delay = 0.0 if on_restart else self.order_retry_s
                    self._schedule_timer("order_payment_expiry", delay, {"type": "ORDER_RETRY"})
            else:
                self._cancel_timer("order_payment_expiry")
                delay = 0.0 if on_restart else self.order_retry_s
                self._schedule_timer("order_retry", delay, {"type": "ORDER_RETRY"})
        else:
            self._cancel_timer("order_retry")
            self._cancel_timer("order_payment_expiry")

        # 5. Audio backlog recheck timer when transaction gate is waiting
        if state.get("gate_since") and not state.get("stopped"):
            self._schedule_timer("backlog", BACKLOG_RECHECK_S, {"type": "BACKLOG_RECHECK"})
        else:
            self._cancel_timer("backlog")

        # 6. Dialogue retry timer (adaptive mode only — cancelled automatically on rollback to legacy)
        raw_dial = state.get("next_dialogue_at")
        if self.dialogue_mode == "adaptive" and raw_dial and not state.get("stopped"):
            try:
                due = datetime.fromisoformat(raw_dial)
                due = due if due.tzinfo is not None else due.replace(tzinfo=UTC)
                now_utc = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
                delay = max(0.0, (due - now_utc).total_seconds())
                self._schedule_timer("dialogue", delay, {"type": "DIALOGUE_RETRY"}, due_at=due)
            except ValueError:
                self._cancel_timer("dialogue")
        else:
            self._cancel_timer("dialogue")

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
                        if ev.type == "GRANT_REVOKED":
                            self._listener_stop.set()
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
                if _is_auth_error(exc):
                    self._listener_stop.set()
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

    async def _listener_producer(
        self,
        listen_started_at: datetime | None,
        resume_gap_from: datetime | None = None,
    ) -> None:
        if self._audio_hub is not None:
            handle = await self._audio_hub.subscribe(
                live_id=self.task.live_id,
                task_id=self.task.task_id,
                client=self.client,
                stt=self.stt,
                room_factory=self._room_factory,
                on_speech=self.submit_speech,
                on_status=self._on_audio_status,
                prompt_provider=lambda: stt_prompt(self._last_state.get("world")),
                trace=self._trace,
                listen_started_at=listen_started_at or self._now(),
                max_listen_minutes=self.task.limits.max_listen_minutes,
                segment_queue_max=self._segment_queue_max,
                stt_timeout_s=self._stt_timeout_s,
                resume_gap_from=resume_gap_from,
            )
            self._listener = handle
            try:
                await self._listener_stop.wait()
            except asyncio.CancelledError:
                pass
            finally:
                await self._audio_hub.unsubscribe(self.task.live_id, self.task.task_id)
                self._on_audio_status("stopped")
            return

        listener = Listener(
            self.client,
            self.stt,
            self.submit_speech,
            max_listen_minutes=self.task.limits.max_listen_minutes,
            segment_queue_max=self._segment_queue_max,
            stt_timeout_s=self._stt_timeout_s,
            prompt_provider=lambda: stt_prompt(self._last_state.get("world")),
            room_factory=self._room_factory,
            trace=self._trace,
            task_id=self.task.task_id,
            on_status=self._on_audio_status,
            now=self._now,
        )
        self._listener = listener
        await listener.run(
            self.task.live_id,
            stop_event=self._listener_stop,
            listen_started_at=listen_started_at,
            resume_gap_from=resume_gap_from,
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

        self._last_state = current_state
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
                resume_gap_from: datetime | None = None
                if has_checkpoint:
                    applied = current_state.get("speech_applied")
                    if isinstance(applied, dict) and applied.get("ended_at"):
                        try:
                            resume_gap_from = datetime.fromisoformat(applied["ended_at"])
                        except ValueError:
                            resume_gap_from = None
                    if resume_gap_from is None:
                        lsa = current_state.get("listen_started_at")
                        if isinstance(lsa, datetime):
                            resume_gap_from = lsa
                        elif isinstance(lsa, str):
                            try:
                                resume_gap_from = datetime.fromisoformat(lsa)
                            except ValueError:
                                resume_gap_from = None
                if resume_gap_from is not None:
                    # Queue RESTART gap BEFORE _started.set() so pre-outage spoken facts & ConfirmCards
                    # are ALWAYS invalidated ahead of any USER_CONFIRMED (COD or MoMo) on recovery.
                    gap_end = max(_utc(resume_gap_from), _utc(self._now()))
                    restart_gap = SellerSpeech(
                        speech_id=f"g_restart_{uuid.uuid4().hex[:8]}",
                        text="",
                        started_at=resume_gap_from,
                        ended_at=gap_end,
                        epoch=None,
                        seq=0,
                        gap=True,
                        gap_reason="RESTART",
                    )
                    await self.inbox.put(InboxItem(kind="speech", payload=restart_gap, received_at=self._now()))
                listen_task = asyncio.create_task(
                    self._listener_producer(current_state.get("listen_started_at"), resume_gap_from=None)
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
                    self._last_state = current_state
                    self._committed_cursor = current_state.get("sse_cursor")
                    self._seen_event_ids = set(current_state.get("seen_event_ids") or [])

                    if item.kind == "speech" and self._listener is not None:
                        sp = item.payload
                        sp_epoch = getattr(sp, "epoch", None) if not isinstance(sp, dict) else sp.get("epoch")
                        sp_seq = getattr(sp, "seq", None) if not isinstance(sp, dict) else sp.get("seq")
                        if sp_epoch is not None and sp_seq is not None:
                            self._listener.mark_applied(sp_epoch, int(sp_seq))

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
        dialogue_mode: Literal["legacy", "shadow", "adaptive"] = "legacy",
        segment_queue_max: int = 8,
        stt_timeout_s: float | None = None,
        llm_budget_capacity: int = 30,
        llm_budget_refill_per_min: float = 4.0,
        llm_budget_reserve_p0: int = 10,
        order_retry_s: float = 5.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.checkpointer = checkpointer or MemorySaver(serde=make_serde())
        self.llm = llm
        self.trace = trace
        self.speech_needs_confirm = speech_needs_confirm
        self.dialogue_mode: Literal["legacy", "shadow", "adaptive"] = dialogue_mode
        self.segment_queue_max = segment_queue_max
        self.stt_timeout_s = stt_timeout_s
        self.llm_budget_capacity = llm_budget_capacity
        self.llm_budget_refill_per_min = llm_budget_refill_per_min
        self.llm_budget_reserve_p0 = llm_budget_reserve_p0
        self.order_retry_s = order_retry_s
        self._now = now
        self._reader_graph = build_graph(
            GraphDeps(
                client=None,
                llm=llm,
                trace=trace,
                now=now,
                speech_needs_confirm=speech_needs_confirm,
                dialogue_mode=dialogue_mode,
                llm_budget_capacity=llm_budget_capacity,
                llm_budget_refill_per_min=llm_budget_refill_per_min,
                llm_budget_reserve_p0=llm_budget_reserve_p0,
            ),
            checkpointer=self.checkpointer,
        )
        self._workers: dict[str, TaskWorker] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._account_tasks: dict[str, str] = {}
        self._audio_hub = LiveAudioHub(now=now)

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
        allowed_payment_methods: set[str] | None = None,
        momo_provider: Any = None,
        order_retry_s: float | None = None,
    ) -> TaskWorker:
        if account_id in self._account_tasks:
            raise TaskLimitError("TASK_RUNNING", "Tài khoản này đang có một task chạy.")
        if len(self._workers) >= self.MAX_TASKS_TOTAL:
            raise TaskLimitError("SYSTEM_LIMIT_EXCEEDED", "Hệ thống đã đạt giới hạn 10 task đồng thời.")

        effective_llm = llm if llm is not None else self.llm
        effective_gw = gateway or ToolGateway(
            client,
            llm=effective_llm,
            trace=self.trace,
            momo_provider=momo_provider,
            allowed_payment_methods=allowed_payment_methods,
            now=self._now,
        )
        deps = GraphDeps(
            client=client,
            llm=effective_llm,
            gateway=effective_gw,
            trace=self.trace,
            now=self._now,
            speech_needs_confirm=self.speech_needs_confirm,
            grant_scopes=grant_scopes,
            audio_mode="on" if stt is not None else "off",
            dialogue_mode=self.dialogue_mode,
            llm_budget_capacity=self.llm_budget_capacity,
            llm_budget_refill_per_min=self.llm_budget_refill_per_min,
            llm_budget_reserve_p0=self.llm_budget_reserve_p0,
            allowed_payment_methods=allowed_payment_methods,
            momo_provider=momo_provider,
        )
        graph = build_graph(deps, checkpointer=self.checkpointer)
        worker = TaskWorker(
            task,
            graph,
            client,
            stt=stt,
            room_factory=room_factory,
            audio_hub=self._audio_hub,
            trace=self.trace,
            order_retry_s=self.order_retry_s if order_retry_s is None else order_retry_s,
            segment_queue_max=self.segment_queue_max,
            stt_timeout_s=self.stt_timeout_s,
            dialogue_mode=self.dialogue_mode,
            now=self._now,
        )
        deps.transcript_pending = lambda state: worker.audio_pending(state, include_open_segment=False)
        deps.audio_pending = worker.audio_pending
        deps.audio_watermark = worker.audio_watermark
        deps.inbox_pending = worker.inbox.pending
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
        await self._audio_hub.stop_all()
