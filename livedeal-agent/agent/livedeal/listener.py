"""LiveKit host-audio listener with VAD segmentation, reconnect token refresh, and listen cap (spec 8.10)."""
import array
import asyncio
import logging
import re
import math
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from livedeal.models import MediaToken, SellerSpeech
from livedeal.platform_client import PlatformError
from livedeal.stt import SpeechToText

log = logging.getLogger(__name__)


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
        max_utterance_s: float = 15.0,
    ):
        self.rms_threshold = rms_threshold
        self.silence_ms = silence_ms
        self.max_utterance_s = max_utterance_s
        self._buf = bytearray()
        self._sample_rate = 16000
        self._started_at: datetime | None = None
        self._last_speech_at: datetime | None = None
        self._silence_acc_ms: float = 0.0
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

    def _emit(self, ended_at: datetime) -> UtteranceSegment:
        seg = UtteranceSegment(
            pcm=bytes(self._buf),
            sample_rate=self._sample_rate,
            started_at=self._started_at or ended_at,
            ended_at=ended_at,
        )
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
        pumps: list[tuple[str, asyncio.Task]] = []

        def _is_host(participant: Any) -> bool:
            return _host_key(participant.identity) == host_key

        def _start_pump(track: Any, identity: str) -> None:
            # The host rejoining (or a second device) replaces the earlier one, so speech is never mixed.
            # Tracks arrive in any order, so an earlier session still in the room is ignored.
            joined = _joined_at(identity)
            if joined and any(_joined_at(other) > joined for other, _ in pumps):
                return
            for other, task in pumps:
                if other != identity:
                    task.cancel()
            task = asyncio.create_task(_pump_track(track))
            pumps.append((identity, task))
            self._stream_tasks.append(task)

        async def _pump_track(track: Any) -> None:
            stream = rtc.AudioStream(track, sample_rate=16000, num_channels=1)
            try:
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
                pass
            finally:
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
    """Listens to the LiveKit host audio track, segments speech with VAD, calls STT, and emits SellerSpeech."""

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
        self._room_factory = room_factory or (lambda: _LiveKitHostRoom(now))
        self._on_cap_reached = on_cap_reached
        self._trace = trace
        self._task_id = task_id
        self._on_status = on_status
        self._now = now
        self._sleep = sleep
        self.stop_reason: str | None = None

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

    async def _handle_segment(self, seg: UtteranceSegment) -> None:
        try:
            text = await self.stt.transcribe(seg.pcm, seg.sample_rate)
        except Exception as exc:
            log.warning("STT failed: %s", exc)
            await self._log_trace("STT_ERROR", {"error": str(exc)})
            return
        cleaned = (text or "").strip()
        if not cleaned:
            await self._log_trace("STT_EMPTY", {})
            return
        speech = SellerSpeech(
            speech_id=f"s_{uuid.uuid4().hex[:8]}",
            text=cleaned,
            started_at=seg.started_at,
            ended_at=seg.ended_at,
        )
        await self.on_speech(speech)

    async def run(self, live_id: str, *, stop_event: asyncio.Event | None = None, listen_started_at: datetime | None = None) -> None:
        started = listen_started_at or self._now()
        retries = 0
        room_failures = 0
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
                heard = False
                try:
                    async for chunk in room.connect_and_stream(token_info):
                        if not heard:
                            heard = True
                            room_failures = 0
                            self._set_status("listening")
                            await self._log_trace("LISTENER_CONNECTED", {"live_id": live_id, "host_identity": token_info.host_identity})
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
                        seg = vad.push(chunk)
                        if seg is not None:
                            await self._handle_segment(seg)
                    if not heard:
                        # Connected and closed with no audio at all: as bad as a failed connect.
                        self._set_status("disconnected")
                        room_failures += 1
                    tail = vad.flush()
                    if tail is not None and (stop_event is None or not stop_event.is_set()) and not self._cap_exceeded(started):
                        await self._handle_segment(tail)
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    log.warning("Listener room error on live %s: %s", live_id, exc)
                    self._set_status("disconnected")
                    await self._log_trace("LISTENER_DISCONNECTED", {"error": str(exc)})
                    room_failures += 1
                finally:
                    close_fn = getattr(room, "close", None)
                    if close_fn is not None:
                        res = close_fn()
                        if asyncio.iscoroutine(res):
                            await res

                if stop_event is not None and stop_event.is_set():
                    return
                await self._sleep(min(5.0, 0.5 * 2 ** room_failures) if room_failures else 0.5)
        finally:
            self._set_status("stopped")
