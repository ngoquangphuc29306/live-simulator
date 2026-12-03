"""The platform gives the host a new LiveKit identity on every join: the listener must keep hearing them."""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from livekit import rtc

from livedeal.listener import _LiveKitHostRoom

T0 = datetime(2026, 11, 27, 9, 5, tzinfo=UTC)
HOST = "5f470002-46b4-470a-99de-1984c5d19586"


class _RtcRoom:
    """Stands in for livekit.rtc.Room so the real subscription callbacks run."""

    def __init__(self):
        self.handlers = {}
        self.remote_participants = {}
        self.connected = asyncio.Event()

    def on(self, event):
        return lambda handler: self.handlers.setdefault(event, handler)

    async def connect(self, url, token, options=None):
        self.connected.set()

    async def disconnect(self):
        pass


class _AudioStream:
    def __init__(self, track, **_):
        self.frames = track.frames

    async def __aiter__(self):
        while True:
            pcm = await self.frames.get()
            yield SimpleNamespace(frame=SimpleNamespace(data=pcm, sample_rate=16000))

    async def aclose(self):
        pass


def _publish(room: _RtcRoom, identity: str) -> asyncio.Queue:
    """A participant publishes audio; the track arrives only if the listener asks for it."""
    frames: asyncio.Queue = asyncio.Queue()
    participant = SimpleNamespace(identity=identity)
    track = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO, frames=frames)
    wanted: list[bool] = []
    publication = SimpleNamespace(kind=rtc.TrackKind.KIND_AUDIO, set_subscribed=wanted.append)
    room.handlers["track_published"](publication, participant)
    if wanted == [True]:
        room.handlers["track_subscribed"](track, publication, participant)
    return frames


@pytest.mark.parametrize("token_host", [HOST, f"host-{HOST}-100"])
async def test_listener_keeps_hearing_the_host_across_rejoins(monkeypatch, token_host):
    room = _RtcRoom()
    monkeypatch.setattr(rtc, "Room", lambda: room)
    monkeypatch.setattr(rtc, "AudioStream", _AudioStream)
    host_room = _LiveKitHostRoom(now=lambda: T0)
    token = SimpleNamespace(url="ws://x", token="t", host_identity=token_host)
    heard: asyncio.Queue = asyncio.Queue()

    async def consume():
        async for chunk in host_room.connect_and_stream(token):
            await heard.put(chunk)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(room.connected.wait(), 2)

    # Nobody else, however their identity is spelled
    for other in (f"viewer-{HOST}-1", f"support-{HOST}-1", "host-00000000-0000-0000-0000-000000000000-1",
                  f"host-{HOST}-1-fake"):
        _publish(room, other).put_nowait(b"no")

    old = None
    for identity, pcm in ((f"host-{HOST}-200", b"first"), (f"host-{HOST}-300", b"again")):
        frames = _publish(room, identity)
        frames.put_nowait(pcm)
        chunk = await asyncio.wait_for(heard.get(), 1)
        assert (chunk.pcm, chunk.participant_identity) == (pcm, token_host)
        if old is not None:
            # a second device must not be mixed into the first: the newest track wins
            old.put_nowait(b"stale")
        old = frames

    # A ghost of an earlier session subscribing late must not take over from the current one
    _publish(room, f"host-{HOST}-100").put_nowait(b"ghost")
    await asyncio.sleep(0.05)
    old.put_nowait(b"still")
    assert (await asyncio.wait_for(heard.get(), 1)).pcm == b"still"

    await asyncio.sleep(0.05)
    assert heard.empty()
    task.cancel()


async def test_broken_microphone_stream_wakes_room_reader(monkeypatch):
    room = _RtcRoom()
    monkeypatch.setattr(rtc, "Room", lambda: room)

    def failed_stream(*args, **kwargs):
        raise ConnectionError("audio track closed")

    monkeypatch.setattr(rtc, "AudioStream", failed_stream)
    host_room = _LiveKitHostRoom(now=lambda: T0)
    token = SimpleNamespace(url="ws://x", token="t", host_identity=HOST)
    reader = asyncio.create_task(anext(host_room.connect_and_stream(token)))
    await asyncio.wait_for(room.connected.wait(), 1)
    _publish(room, HOST)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(reader, 1)


async def test_reconnect_emits_disconnected_gap_before_new_speech():
    import array
    from datetime import timedelta
    from livedeal.listener import AudioChunk, Listener
    from livedeal.models import MediaToken, SellerSpeech
    from livedeal.stt import FakeSpeechToText
    from tests.fakes import FakePlatform

    def _pcm(amp: int, ms: int = 300) -> bytes:
        return array.array("h", [amp] * int(16000 * ms / 1000)).tobytes()

    fp = FakePlatform()
    attempt = 0
    t_before_drop = T0 + timedelta(milliseconds=300)
    t_after_rejoin = T0 + timedelta(seconds=15)

    class DroppingRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                yield AudioChunk(_pcm(2000, 300), 16000, T0, token_info.host_identity)
                yield AudioChunk(_pcm(0, 700), 16000, t_before_drop, token_info.host_identity)
                raise ConnectionError("network drop")
            yield AudioChunk(_pcm(2000, 300), 16000, t_after_rejoin, token_info.host_identity)
            yield AudioChunk(_pcm(0, 700), 16000, t_after_rejoin + timedelta(milliseconds=300), token_info.host_identity)

        async def close(self):
            pass

    stop = asyncio.Event()
    received: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        received.append(sp)
        if len(received) == 3:
            stop.set()

    async def no_sleep(_):
        pass

    listener = Listener(
        fp,
        FakeSpeechToText(["trước rớt", "sau nối lại"]),
        on_speech,
        room_factory=DroppingRoom,
        now=lambda: T0,
        sleep=no_sleep,
    )
    await asyncio.wait_for(listener.run(fp.live.live_id, stop_event=stop), timeout=2.0)

    assert len(received) == 3
    assert received[0].gap is False and received[0].text == "trước rớt"
    assert received[1].gap is True and received[1].gap_reason == "DISCONNECTED"
    assert received[1].started_at == t_before_drop
    assert received[1].ended_at == t_after_rejoin
    assert received[2].gap is False and received[2].text == "sau nối lại"
    assert received[0].seq < received[1].seq < received[2].seq


async def test_vad_tail_is_transcribed_before_the_disconnect_gap():
    import array
    from datetime import timedelta
    from livedeal.listener import AudioChunk, Listener
    from livedeal.models import MediaToken, SellerSpeech
    from livedeal.stt import FakeSpeechToText
    from tests.fakes import FakePlatform

    def _pcm(amp: int, ms: int = 300) -> bytes:
        return array.array("h", [amp] * int(16000 * ms / 1000)).tobytes()

    fp = FakePlatform()
    attempt = 0

    class MidSpeechDropRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            nonlocal attempt
            attempt += 1
            if attempt == 1:
                # Speech without trailing silence -> VAD still open when disconnect strikes
                yield AudioChunk(_pcm(2000, 400), 16000, T0, token_info.host_identity)
                raise ConnectionError("dropped mid-sentence")
            yield AudioChunk(_pcm(2000, 300), 16000, T0 + timedelta(seconds=10), token_info.host_identity)
            yield AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(seconds=10, milliseconds=300), token_info.host_identity)

        async def close(self):
            pass

    stop = asyncio.Event()
    received: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        received.append(sp)
        if len(received) == 3:
            stop.set()

    async def no_sleep(_):
        pass

    listener = Listener(
        fp,
        FakeSpeechToText(["đuôi câu trước rớt", "câu mới"]),
        on_speech,
        room_factory=MidSpeechDropRoom,
        now=lambda: T0,
        sleep=no_sleep,
    )
    await asyncio.wait_for(listener.run(fp.live.live_id, stop_event=stop), timeout=2.0)

    assert [(s.gap, s.gap_reason, s.text) for s in received] == [
        (False, None, "đuôi câu trước rớt"),
        (True, "DISCONNECTED", ""),
        (False, None, "câu mới"),
    ]
    assert [s.seq for s in received] == [1, 2, 3]


async def test_restart_with_checkpoint_emits_restart_gap_first():
    import array
    from datetime import timedelta
    from langgraph.checkpoint.memory import MemorySaver
    from livedeal.graph import make_serde
    from livedeal.listener import AudioChunk
    from livedeal.models import MediaToken
    from livedeal.runtime import Supervisor
    from livedeal.stt import FakeSpeechToText
    from tests.fakes import FakePlatform
    from tests.test_runtime import make_task

    def _pcm(amp: int, ms: int = 300) -> bytes:
        return array.array("h", [amp] * int(16000 * ms / 1000)).tobytes()

    now_ref = [T0]
    fp = FakePlatform(now=lambda: now_ref[0])
    saver = MemorySaver(serde=make_serde())
    task = make_task("t_restart_gap")

    # First run creates checkpoint while live is running
    sup1 = Supervisor(checkpointer=saver, now=lambda: now_ref[0])
    w1 = await sup1.start(task, account_id="acc-rg", client=fp)
    await w1.wait_idle()
    await sup1.stop_all()

    # Restart 30s later with audio enabled -> RESTART gap emitted before new speech
    now_ref[0] = T0 + timedelta(seconds=30)
    traces: list[tuple[str, str, dict]] = []

    class TraceSpy:
        async def log(self, task_id, node, reason_code, evidence, data, latency_ms):
            traces.append((node, reason_code, dict(data)))

    done_streaming = asyncio.Event()

    class SingleSpeechRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            yield AudioChunk(_pcm(2000, 300), 16000, now_ref[0], token_info.host_identity)
            yield AudioChunk(_pcm(0, 700), 16000, now_ref[0] + timedelta(milliseconds=300), token_info.host_identity)
            done_streaming.set()
            await asyncio.sleep(5.0)

        async def close(self):
            pass

    sup2 = Supervisor(checkpointer=saver, trace=TraceSpy(), now=lambda: now_ref[0])
    w2 = await sup2.start(
        task,
        account_id="acc-rg",
        client=fp,
        stt=FakeSpeechToText(["sau khi khởi động lại"]),
        room_factory=SingleSpeechRoom,
    )
    await asyncio.wait_for(done_streaming.wait(), timeout=2.0)
    for _ in range(50):
        speech_traces = [d for n, r, d in traces if n == "perceive" and r == "SPEECH"]
        if len(speech_traces) >= 2:
            break
        await asyncio.sleep(0.02)
    await sup2.stop_all()

    speech_traces = [d for n, r, d in traces if n == "perceive" and r == "SPEECH"]
    assert len(speech_traces) >= 2
    assert speech_traces[0]["gap"] is True and speech_traces[0]["gap_reason"] == "RESTART"
    assert speech_traces[1]["gap"] is False and speech_traces[1]["text"] == "sau khi khởi động lại"
    assert speech_traces[0]["seq"] < speech_traces[1]["seq"]


async def test_restart_of_a_scheduled_live_emits_no_gap():
    import array
    from datetime import timedelta
    from langgraph.checkpoint.memory import MemorySaver
    from livedeal.graph import make_serde
    from livedeal.listener import AudioChunk
    from livedeal.models import MediaToken
    from livedeal.runtime import Supervisor
    from livedeal.stt import FakeSpeechToText
    from tests.fakes import FakePlatform
    from tests.test_runtime import make_task

    def _pcm(amp: int, ms: int = 300) -> bytes:
        return array.array("h", [amp] * int(16000 * ms / 1000)).tobytes()

    now_ref = [T0]
    fp = FakePlatform(now=lambda: now_ref[0])
    fp.live = fp.live.model_copy(update={"status": "scheduled"})
    saver = MemorySaver(serde=make_serde())
    task = make_task("t_sched_restart")

    sup1 = Supervisor(checkpointer=saver, now=lambda: now_ref[0])
    w1 = await sup1.start(task, account_id="acc-sr", client=fp)
    await w1.wait_idle()
    await sup1.stop_all()

    traces: list[tuple[str, str, dict]] = []

    class TraceSpy:
        async def log(self, task_id, node, reason_code, evidence, data, latency_ms):
            traces.append((node, reason_code, dict(data)))

    done_streaming = asyncio.Event()

    class SingleSpeechRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            yield AudioChunk(_pcm(2000, 300), 16000, now_ref[0], token_info.host_identity)
            yield AudioChunk(_pcm(0, 700), 16000, now_ref[0] + timedelta(milliseconds=300), token_info.host_identity)
            done_streaming.set()
            await asyncio.sleep(5.0)

        async def close(self):
            pass

    sup2 = Supervisor(checkpointer=saver, trace=TraceSpy(), now=lambda: now_ref[0])
    w2 = await sup2.start(
        task,
        account_id="acc-sr",
        client=fp,
        stt=FakeSpeechToText(["chào cả nhà"]),
        room_factory=SingleSpeechRoom,
    )
    await w2.wait_idle()
    # Now live starts -> listener starts fresh without RESTART gap
    now_ref[0] = T0 + timedelta(seconds=60)
    fp.live = fp.live.model_copy(update={"status": "live"})
    fp._next_live_event("LIVE_STARTED", {"startedAt": now_ref[0].isoformat()})
    await asyncio.wait_for(done_streaming.wait(), timeout=2.0)
    for _ in range(50):
        speech_traces = [d for n, r, d in traces if n == "perceive" and r == "SPEECH"]
        if speech_traces:
            break
        await asyncio.sleep(0.02)
    await sup2.stop_all()

    speech_traces = [d for n, r, d in traces if n == "perceive" and r == "SPEECH"]
    assert len(speech_traces) == 1
    assert speech_traces[0]["gap"] is False
    assert speech_traces[0]["text"] == "chào cả nhà"
