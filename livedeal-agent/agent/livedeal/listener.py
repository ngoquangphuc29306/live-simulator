"""LiveKit host-audio listener with VAD segmentation, bounded STT worker, ordered gaps, and listen cap."""
import array
import asyncio
from collections import deque
import logging
import math
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from livedeal.models import MediaToken, SellerSpeech
from livedeal.platform_client import PlatformError
from livedeal.stt import SpeechToText

log = logging.getLogger(__name__)

GapReason = Literal["OVERFLOW", "STT_FAILED", "STT_TIMEOUT", "DISCONNECTED", "RESTART"]


@dataclass
class AudioChunk:
    pcm: bytes
    sample_rate: int
    timestamp: datetime
    participant_identity: str | None = None


@dataclass
class UtteranceSegment:
    pcm: bytes
    sample_rate: int
    started_at: datetime
    ended_at: datetime


@dataclass
class AudioProgress:
    epoch: str
    listening: bool
    heard_until: datetime | None
    vad_open_since: datetime | None
    pending: dict[int, datetime]
    emitted: dict[int, datetime]
    gaps: int


@dataclass
class _QueuedItem:
    seq: int
    started_at: datetime
    ended_at: datetime
    segment: UtteranceSegment | None = None
    gap_reason: GapReason | None = None


def pcm16_rms(pcm: bytes) -> float:
    """Computes RMS amplitude of signed 16-bit little-endian PCM bytes."""
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[:usable])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return math.sqrt(mean_sq)


class VadSegmenter:
    """Energy-based VAD: cuts utterances on >= silence_ms silence or >= max_utterance_s duration."""

    def __init__(
        self,
        *,
        rms_threshold: float = 300.0,
        silence_ms: int = 600,
        min_speech_ms: int = 250,
        max_utterance_s: float = 15.0,
    ):
        self.rms_threshold = rms_threshold
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_utterance_s = max_utterance_s
        self._buf = bytearray()
        self._sample_rate = 16000
        self._started_at: datetime | None = None
        self._last_speech_at: datetime | None = None
        self._silence_acc_ms: float = 0.0
        self._voiced_ms: float = 0.0
        self._duration_ms: float = 0.0

    def push(self, chunk: AudioChunk) -> UtteranceSegment | None:
        num_samples = len(chunk.pcm) // 2
        if num_samples == 0 or chunk.sample_rate <= 0:
            return None
        frame_ms = (num_samples / chunk.sample_rate) * 1000.0
        is_speech = pcm16_rms(chunk.pcm) >= self.rms_threshold

        if is_speech:
            if self._started_at is None:
                self._started_at = chunk.timestamp
                self._sample_rate = chunk.sample_rate
                self._buf.clear()
                self._duration_ms = 0.0
            self._buf.extend(chunk.pcm)
            self._last_speech_at = chunk.timestamp + timedelta(milliseconds=frame_ms)
            self._voiced_ms += frame_ms
            self._silence_acc_ms = 0.0
            self._duration_ms += frame_ms
            if self._duration_ms >= self.max_utterance_s * 1000.0:
                return self._emit(self._last_speech_at)
            return None

        if self._started_at is not None:
            self._buf.extend(chunk.pcm)
            self._silence_acc_ms += frame_ms
            self._duration_ms += frame_ms
            if self._silence_acc_ms >= self.silence_ms or self._duration_ms >= self.max_utterance_s * 1000.0:
                ended = self._last_speech_at or chunk.timestamp
                return self._emit(ended)
        return None

    def flush(self) -> UtteranceSegment | None:
        if self._started_at is None or not self._buf:
            return None
        ended = self._last_speech_at or self._started_at
        return self._emit(ended)

    def _emit(self, ended_at: datetime) -> UtteranceSegment | None:
        seg = None
        if self._voiced_ms >= self.min_speech_ms:
            seg = UtteranceSegment(
                pcm=bytes(self._buf),
                sample_rate=self._sample_rate,
                started_at=self._started_at or ended_at,
                ended_at=ended_at,
            )
        self._voiced_ms = 0.0
        self._buf.clear()
        self._started_at = None
        self._last_speech_at = None
        self._silence_acc_ms = 0.0
        self._duration_ms = 0.0
        return seg


def _host_key(identity: str) -> str:
    """The platform signs the host as `{id}` or `host-{id}-{timestamp}`, new on every join."""
    match = re.fullmatch(r"host-([0-9a-fA-F-]{36})-\d+", identity)
    return match.group(1) if match else identity


def _joined_at(identity: str) -> int:
    """Timestamp of a `host-{id}-{timestamp}` session; 0 for the bare id the seller page publishes with."""
    match = re.fullmatch(r"host-[0-9a-fA-F-]{36}-(\d+)", identity)
    return int(match.group(1)) if match else 0


class _LiveKitHostRoom:
    """Production LiveKit room wrapper subscribing ONLY to the host's audio track."""

    def __init__(self, now: Callable[[], datetime]):
        self._now = now
        self._room: Any = None
        self._audio_queue: asyncio.Queue[AudioChunk | None] = asyncio.Queue()
        self._stream_tasks: list[asyncio.Task] = []
        self._closed = False

    async def connect_and_stream(self, token_info: MediaToken) -> AsyncIterator[AudioChunk]:
        from livekit import rtc

        room = rtc.Room()
        self._room = room
        host_id = token_info.host_identity
        host_key = _host_key(host_id)
        active_identity = ""
        active_track = None
        active_task: asyncio.Task | None = None

        def _is_host(participant: Any) -> bool:
            return _host_key(participant.identity) == host_key

        def _start_pump(track: Any, identity: str) -> None:
            nonlocal active_identity, active_track, active_task
            # The host rejoining (or a second device) replaces the earlier one, so speech is never mixed.
            # Tracks arrive in any order, so an earlier session still in the room is ignored.
            joined = _joined_at(identity)
            if active_track is track or (joined and _joined_at(active_identity) > joined):
                return
            if active_task is not None:
                active_task.cancel()
            active_identity, active_track = identity, track
            active_task = asyncio.create_task(_pump_track(track))
            self._stream_tasks.append(active_task)

        async def _pump_track(track: Any) -> None:
            stream = None
            try:
                stream = rtc.AudioStream(track, sample_rate=16000, num_channels=1)
                async for event in stream:
                    frame = event.frame
                    await self._audio_queue.put(
                        AudioChunk(
                            pcm=bytes(frame.data),
                            sample_rate=frame.sample_rate,
                            timestamp=self._now(),
                            participant_identity=host_id,
                        )
                    )
            except asyncio.CancelledError:
                return
            except Exception as exc:
                log.warning("Host audio stream ended (%s)", type(exc).__name__)
            finally:
                if active_track is track and not self._closed:
                    self._audio_queue.put_nowait(None)
                if stream is not None:
                    await stream.aclose()

        @room.on("track_published")
        def _on_published(publication: Any, participant: Any) -> None:
            if _is_host(participant) and publication.kind == rtc.TrackKind.KIND_AUDIO:
                publication.set_subscribed(True)

        @room.on("track_subscribed")
        def _on_subscribed(track: Any, publication: Any, participant: Any) -> None:
            if _is_host(participant) and track.kind == rtc.TrackKind.KIND_AUDIO:
                _start_pump(track, participant.identity)

        @room.on("disconnected")
        def _on_disconnected(*_args: Any) -> None:
            self._audio_queue.put_nowait(None)

        opts = rtc.RoomOptions(auto_subscribe=False)
        await room.connect(token_info.url, token_info.token, options=opts)
        for participant in room.remote_participants.values():
            if not _is_host(participant):
                continue
            for pub in participant.track_publications.values():
                if pub.kind == rtc.TrackKind.KIND_AUDIO:
                    pub.set_subscribed(True)
                    if pub.track is not None:
                        _start_pump(pub.track, participant.identity)

        try:
            while not self._closed:
                chunk = await self._audio_queue.get()
                if chunk is None:
                    break
                yield chunk
        finally:
            await self.close()

    async def close(self) -> None:
        self._closed = True
        for t in self._stream_tasks:
            t.cancel()
        if self._stream_tasks:
            await asyncio.gather(*self._stream_tasks, return_exceptions=True)
            self._stream_tasks.clear()
        if self._room is not None:
            try:
                await self._room.disconnect()
            except Exception:
                pass
            self._room = None


class Listener:
    """Listens to the LiveKit host audio track, segments speech with VAD, transcribes on a bounded FIFO worker, and emits ordered SellerSpeech/gaps."""

    def __init__(
        self,
        client: Any,
        stt: SpeechToText,
        on_speech: Callable[[SellerSpeech], Awaitable[Any]],
        *,
        max_listen_minutes: int = 60,
        silence_ms: int = 600,
        max_utterance_s: float = 15.0,
        rms_threshold: float = 300.0,
        segment_queue_max: int = 8,
        stt_timeout_s: float = 18.0,
        prompt_provider: Callable[[], str | None] | None = None,
        epoch: str | None = None,
        room_factory: Callable[[], Any] | None = None,
        on_cap_reached: Callable[[], Awaitable[Any]] | None = None,
        trace: Any = None,
        task_id: str | None = None,
        on_status: Callable[[str], None] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ):
        self.client = client
        self.stt = stt
        self.on_speech = on_speech
        self.max_listen_minutes = max_listen_minutes
        self.silence_ms = silence_ms
        self.max_utterance_s = max_utterance_s
        self.rms_threshold = rms_threshold
        self.segment_queue_max = max(1, int(segment_queue_max))
        self.stt_timeout_s = float(stt_timeout_s)
        self._prompt_provider = prompt_provider
        self.epoch: str = epoch or f"ep_{uuid.uuid4().hex[:8]}"
        self._room_factory = room_factory or (lambda: _LiveKitHostRoom(now))
        self._on_cap_reached = on_cap_reached
        self._trace = trace
        self._task_id = task_id
        self._on_status = on_status
        self._now = now
        self._sleep = sleep
        self.stop_reason: str | None = None

        self._seq: int = 0
        self._listening: bool = False
        self._heard_until: datetime | None = None
        self._active_vad: VadSegmenter | None = None
        self._pending: dict[int, datetime] = {}
        self._emitted: dict[int, datetime] = {}
        self._gaps: int = 0
        self._deque: deque[_QueuedItem] = deque()
        self._cond: asyncio.Condition | None = None
        self._worker_eof: bool = False

    def progress(self) -> AudioProgress:
        vad_open = self._active_vad._started_at if self._active_vad is not None else None
        return AudioProgress(
            epoch=self.epoch,
            listening=self._listening,
            heard_until=self._heard_until,
            vad_open_since=vad_open,
            pending=dict(self._pending),
            emitted=dict(self._emitted),
            gaps=self._gaps,
        )

    def mark_applied(self, epoch: str, seq: int) -> None:
        if epoch != self.epoch:
            return
        for k in [k for k in self._emitted if k <= seq]:
            self._emitted.pop(k, None)

    def _set_status(self, status: str) -> None:
        if self._on_status is not None:
            try:
                self._on_status(status)
            except Exception:
                pass

    async def _log_trace(self, reason_code: str, data: dict[str, Any] | None = None) -> None:
        if self._trace is not None and self._task_id is not None:
            try:
                await self._trace.log(self._task_id, "listener", reason_code, [], data or {}, None)
            except Exception:
                pass

    def _cap_exceeded(self, started: datetime) -> bool:
        return (self._now() - started).total_seconds() >= self.max_listen_minutes * 60

    def _merge_adjacent_overflow_gaps(self) -> None:
        if len(self._deque) < 2:
            return
        merged: deque[_QueuedItem] = deque()
        for item in self._deque:
            if (
                merged
                and merged[-1].segment is None
                and merged[-1].gap_reason == "OVERFLOW"
                and item.segment is None
                and item.gap_reason == "OVERFLOW"
            ):
                prev = merged[-1]
                prev.started_at = min(prev.started_at, item.started_at)
                prev.ended_at = max(prev.ended_at, item.ended_at)
                self._pending.pop(item.seq, None)
            else:
                merged.append(item)
        self._deque = merged

    async def _enqueue_segment(self, seg: UtteranceSegment) -> int:
        cond = self._cond
        assert cond is not None
        async with cond:
            self._seq += 1
            seq = self._seq
            self._pending[seq] = seg.started_at

            # Keep at most segment_queue_max buffered audio segments; overflow replaces the oldest in place with a gap.
            while sum(1 for it in self._deque if it.segment is not None) >= self.segment_queue_max:
                for idx, it in enumerate(self._deque):
                    if it.segment is not None:
                        self._deque[idx] = _QueuedItem(
                            seq=it.seq,
                            started_at=it.started_at,
                            ended_at=it.ended_at,
                            segment=None,
                            gap_reason="OVERFLOW",
                        )
                        self._merge_adjacent_overflow_gaps()
                        break

            self._deque.append(
                _QueuedItem(
                    seq=seq,
                    started_at=seg.started_at,
                    ended_at=seg.ended_at,
                    segment=seg,
                )
            )
            cond.notify_all()
            return seq

    async def _enqueue_gap(self, started_at: datetime, ended_at: datetime, reason: GapReason) -> int:
        cond = self._cond
        assert cond is not None
        async with cond:
            self._seq += 1
            seq = self._seq
            self._pending[seq] = started_at
            self._deque.append(
                _QueuedItem(
                    seq=seq,
                    started_at=started_at,
                    ended_at=ended_at,
                    segment=None,
                    gap_reason=reason,
                )
            )
            cond.notify_all()
            return seq

    def _call_stt(self, pcm: bytes, sample_rate: int, prompt: str | None) -> Awaitable[str]:
        if prompt is not None:
            try:
                return self.stt.transcribe(pcm, sample_rate, prompt=prompt)
            except TypeError:
                pass
        return self.stt.transcribe(pcm, sample_rate)

    async def _handle_segment(self, item: _QueuedItem) -> None:
        if item.segment is None:
            speech = SellerSpeech(
                speech_id=f"g_{uuid.uuid4().hex[:8]}",
                text="",
                started_at=item.started_at,
                ended_at=item.ended_at,
                epoch=self.epoch,
                seq=item.seq,
                gap=True,
                gap_reason=item.gap_reason,
            )
            self._gaps += 1
            self._emitted[item.seq] = item.started_at
            self._pending.pop(item.seq, None)
            await self._log_trace(
                "SPEECH_GAP_EMITTED",
                {"epoch": self.epoch, "seq": item.seq, "reason": item.gap_reason},
            )
            await self.on_speech(speech)
            return

        seg = item.segment
        prompt: str | None = None
        if self._prompt_provider is not None:
            try:
                prompt = self._prompt_provider()
            except Exception:
                prompt = None

        gap_reason: GapReason | None = None
        text = ""
        try:
            text = await asyncio.wait_for(
                self._call_stt(seg.pcm, seg.sample_rate, prompt),
                timeout=self.stt_timeout_s,
            )
        except TimeoutError:
            log.warning("STT timed out after %.1fs (seq=%d)", self.stt_timeout_s, item.seq)
            await self._log_trace("STT_TIMEOUT", {"epoch": self.epoch, "seq": item.seq, "timeout_s": self.stt_timeout_s})
            gap_reason = "STT_TIMEOUT"
        except asyncio.CancelledError:
            self._pending.pop(item.seq, None)
            raise
        except Exception as exc:
            log.warning("STT failed: %s", exc)
            await self._log_trace("STT_ERROR", {"epoch": self.epoch, "seq": item.seq, "error": str(exc)})
            gap_reason = "STT_FAILED"

        cleaned = (text or "").strip() if gap_reason is None else ""
        if gap_reason is None and not any(char.isalnum() for char in cleaned):
            await self._log_trace("STT_EMPTY", {"epoch": self.epoch, "seq": item.seq})
            self._pending.pop(item.seq, None)
            return

        if gap_reason is not None:
            speech = SellerSpeech(
                speech_id=f"g_{uuid.uuid4().hex[:8]}",
                text="",
                started_at=seg.started_at,
                ended_at=seg.ended_at,
                epoch=self.epoch,
                seq=item.seq,
                gap=True,
                gap_reason=gap_reason,
            )
            self._gaps += 1
            self._emitted[item.seq] = seg.started_at
            self._pending.pop(item.seq, None)
            await self.on_speech(speech)
            return

        speech = SellerSpeech(
            speech_id=f"s_{uuid.uuid4().hex[:8]}",
            text=cleaned,
            started_at=seg.started_at,
            ended_at=seg.ended_at,
            epoch=self.epoch,
            seq=item.seq,
            gap=False,
            gap_reason=None,
        )
        self._emitted[item.seq] = seg.started_at
        self._pending.pop(item.seq, None)
        await self.on_speech(speech)

    async def _stt_worker(self, stop_event: asyncio.Event | None) -> None:
        cond = self._cond
        assert cond is not None
        while True:
            async with cond:
                while not self._deque and not self._worker_eof:
                    if stop_event is not None and stop_event.is_set():
                        return
                    await cond.wait()
                if stop_event is not None and stop_event.is_set():
                    return
                if not self._deque:
                    return
                item = self._deque.popleft()
            await self._handle_segment(item)

    async def run(
        self,
        live_id: str,
        *,
        stop_event: asyncio.Event | None = None,
        listen_started_at: datetime | None = None,
        resume_gap_from: datetime | None = None,
    ) -> None:
        started = listen_started_at or self._now()
        pending_restart_gap = resume_gap_from
        disconnect_at: datetime | None = None
        retries = 0
        room_failures = 0
        self._cond = asyncio.Condition()
        try:
            while stop_event is None or not stop_event.is_set():
                if self._cap_exceeded(started):
                    self.stop_reason = "LISTEN_CAP_REACHED"
                    await self._log_trace("LISTEN_CAP_REACHED", {"max_listen_minutes": self.max_listen_minutes})
                    if self._on_cap_reached is not None:
                        await self._on_cap_reached()
                    return

                self._set_status("connecting")
                try:
                    token_info = await self.client.get_media_token(live_id)
                except PlatformError as exc:
                    if exc.status == 401 or exc.code in ("GRANT_REVOKED", "GRANT_EXPIRED"):
                        self.stop_reason = exc.code
                        self._set_status("stopped")
                        await self._log_trace("LISTENER_STOPPED_AUTH", {"code": exc.code})
                        return
                    self._set_status("disconnected")
                    await self._log_trace("MEDIA_TOKEN_ERROR", {"code": exc.code})
                    retries += 1
                    await self._sleep(min(2.0, 0.5 * retries))
                    continue
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    self._set_status("disconnected")
                    await self._log_trace("MEDIA_TOKEN_ERROR", {"error": str(exc)})
                    retries += 1
                    await self._sleep(min(2.0, 0.5 * retries))
                    continue

                retries = 0
                room = self._room_factory()
                vad = VadSegmenter(
                    rms_threshold=self.rms_threshold,
                    silence_ms=self.silence_ms,
                    max_utterance_s=self.max_utterance_s,
                )
                self._active_vad = vad
                self._worker_eof = False
                worker_task = asyncio.create_task(self._stt_worker(stop_event))
                heard = False
                try:
                    async for chunk in room.connect_and_stream(token_info):
                        if stop_event is not None and stop_event.is_set():
                            break
                        if chunk.participant_identity is not None and chunk.participant_identity != token_info.host_identity:
                            continue
                        if self._cap_exceeded(started):
                            self.stop_reason = "LISTEN_CAP_REACHED"
                            await self._log_trace("LISTEN_CAP_REACHED", {"max_listen_minutes": self.max_listen_minutes})
                            if self._on_cap_reached is not None:
                                await self._on_cap_reached()
                            return
                        if not heard:
                            heard = True
                            room_failures = 0
                            self._listening = True
                            self._set_status("listening")
                            await self._log_trace("LISTENER_CONNECTED", {"live_id": live_id, "host_identity": token_info.host_identity})
                            if pending_restart_gap is not None:
                                gap_end = chunk.timestamp if chunk.timestamp >= pending_restart_gap else max(pending_restart_gap, self._now())
                                await self._enqueue_gap(pending_restart_gap, gap_end, "RESTART")
                                pending_restart_gap = None
                                disconnect_at = None
                            elif disconnect_at is not None:
                                gap_end = max(disconnect_at, chunk.timestamp)
                                await self._enqueue_gap(disconnect_at, gap_end, "DISCONNECTED")
                                disconnect_at = None
                        self._heard_until = chunk.timestamp
                        seg = vad.push(chunk)
                        if seg is not None:
                            await self._enqueue_segment(seg)
                    if not heard:
                        # Connected and closed with no audio at all: as bad as a failed connect.
                        self._set_status("disconnected")
                        room_failures += 1
                    tail = vad.flush()
                    if tail is not None and (stop_event is None or not stop_event.is_set()) and not self._cap_exceeded(started):
                        await self._enqueue_segment(tail)
                    if heard and self._heard_until is not None:
                        disconnect_at = self._heard_until
                except asyncio.CancelledError:
                    worker_task.cancel()
                    await asyncio.gather(worker_task, return_exceptions=True)
                    return
                except Exception as exc:
                    tail = vad.flush()
                    if tail is not None and (stop_event is None or not stop_event.is_set()) and not self._cap_exceeded(started):
                        await self._enqueue_segment(tail)
                    if heard and self._heard_until is not None:
                        disconnect_at = self._heard_until
                    log.warning("Listener room error on live %s: %s", live_id, exc)
                    self._set_status("disconnected")
                    await self._log_trace("LISTENER_DISCONNECTED", {"error": str(exc)})
                    room_failures += 1
                finally:
                    self._listening = False
                    self._active_vad = None
                    async with self._cond:
                        self._worker_eof = True
                        self._cond.notify_all()
                    if not worker_task.done():
                        if (stop_event is not None and stop_event.is_set()) or self.stop_reason == "LISTEN_CAP_REACHED":
                            worker_task.cancel()
                        await asyncio.gather(worker_task, return_exceptions=True)
                    close_fn = getattr(room, "close", None)
                    if close_fn is not None:
                        res = close_fn()
                        if asyncio.iscoroutine(res):
                            await res

                if stop_event is not None and stop_event.is_set():
                    return
                await self._sleep(min(5.0, 0.5 * 2 ** room_failures) if room_failures else 0.5)
        finally:
            self._listening = False
            self._active_vad = None
            self._set_status("stopped")
