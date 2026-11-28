import array
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from livedeal.listener import AudioChunk, Listener, VadSegmenter
from livedeal.models import MediaToken, SellerSpeech
from livedeal.platform_client import PlatformError
from livedeal.stt import FakeSpeechToText, OpenAiSpeechToText
from tests.fakes import FakePlatform

T0 = datetime(2026, 11, 27, 9, 0, 0, tzinfo=UTC)


def _pcm(amplitude: int, duration_ms: int = 200, sample_rate: int = 16000) -> bytes:
    n_samples = int(sample_rate * duration_ms / 1000)
    return array.array("h", [amplitude] * n_samples).tobytes()


class FakeRoom:
    """Simulated multi-participant room emitting chunks from ALL tracks so Listener itself must filter."""

    def __init__(self, tracks: dict[str, list[AudioChunk]]):
        self.tracks = tracks
        self.tokens_used: list[str] = []
        self.closed = False

    async def connect_and_stream(self, token_info: MediaToken):
        self.tokens_used.append(token_info.token)
        for identity, chunks in self.tracks.items():
            for chunk in chunks:
                yield AudioChunk(
                    pcm=chunk.pcm,
                    sample_rate=chunk.sample_rate,
                    timestamp=chunk.timestamp,
                    participant_identity=identity,
                )

    async def close(self):
        self.closed = True


async def no_sleep(_):
    pass


async def test_listener_only_transcribes_host_track():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    host_chunks = [
        AudioChunk(_pcm(2000, 300), 16000, T0),
        AudioChunk(_pcm(2000, 300), 16000, T0 + timedelta(milliseconds=300)),
        AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=600)),
    ]
    guest_chunks = [
        AudioChunk(_pcm(4000, 500), 16000, T0),
        AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=500)),
    ]
    # Put viewer track FIRST to prove Listener ignores non-host tracks completely
    room = FakeRoom({"viewer-999": guest_chunks, host_id: host_chunks})
    stop = asyncio.Event()
    heard: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        heard.append(sp)
        stop.set()

    stt = FakeSpeechToText(["con này năm phẩy năm lít nha"])
    listener = Listener(
        fp,
        stt,
        on_speech,
        room_factory=lambda: room,
        now=lambda: T0,
        sleep=no_sleep,
    )
    await listener.run(fp.live.live_id, stop_event=stop)

    assert len(stt.calls) == 1
    assert len(heard) == 1 and heard[0].text == "con này năm phẩy năm lít nha"


async def test_listener_ignores_empty_or_failed_stt():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    chunks = [
        AudioChunk(_pcm(2000, 300), 16000, T0),
        AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=300)),
        AudioChunk(_pcm(2000, 300), 16000, T0 + timedelta(seconds=2)),
        AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=2300)),
        AudioChunk(_pcm(2000, 300), 16000, T0 + timedelta(seconds=4)),
        AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=4300)),
    ]
    stop = asyncio.Event()
    heard: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        heard.append(sp)
        stop.set()

    stt = FakeSpeechToText([RuntimeError("stt hiccup"), "   ", "nồi 5,5 lít"])
    listener = Listener(
        fp,
        stt,
        on_speech,
        room_factory=lambda: FakeRoom({host_id: chunks}),
        now=lambda: T0,
        sleep=no_sleep,
    )
    await listener.run(fp.live.live_id, stop_event=stop)
    assert len(stt.calls) == 3
    assert [s.text for s in heard] == ["nồi 5,5 lít"]


async def test_listener_stops_on_401():
    fp = FakePlatform()
    fp.revoked = True
    heard: list[SellerSpeech] = []
    rooms_created = 0

    def factory():
        nonlocal rooms_created
        rooms_created += 1
        return FakeRoom({})

    async def on_speech(sp: SellerSpeech):
        heard.append(sp)

    listener = Listener(fp, FakeSpeechToText(), on_speech, room_factory=factory, now=lambda: T0, sleep=no_sleep)
    await listener.run(fp.live.live_id)

    assert listener.stop_reason == "GRANT_REVOKED"
    assert rooms_created == 0
    assert heard == []


async def test_listen_cap_stops_listener():
    fp = FakePlatform()
    clock = [T0]
    cap_notified = False

    async def on_cap():
        nonlocal cap_notified
        cap_notified = True

    async def on_speech(sp: SellerSpeech):
        pass

    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    class AdvancingRoom:
        async def connect_and_stream(self, token_info):
            yield AudioChunk(_pcm(2000, 200), 16000, clock[0])
            clock[0] = T0 + timedelta(minutes=61)
            yield AudioChunk(_pcm(2000, 200), 16000, clock[0])

        async def close(self):
            pass

    listener = Listener(
        fp,
        FakeSpeechToText(["hello"]),
        on_speech,
        max_listen_minutes=60,
        room_factory=AdvancingRoom,
        on_cap_reached=on_cap,
        now=lambda: clock[0],
        sleep=no_sleep,
    )
    await listener.run(fp.live.live_id)

    assert listener.stop_reason == "LISTEN_CAP_REACHED"
    assert cap_notified is True


async def test_listener_fetches_fresh_token_on_reconnect():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    tokens_seen: list[str] = []
    stop = asyncio.Event()
    attempt = 0

    class ReconnectRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            nonlocal attempt
            attempt += 1
            tokens_seen.append(token_info.token)
            if attempt == 1:
                raise ConnectionError("dropped")
            yield AudioChunk(_pcm(2000, 300), 16000, T0)
            yield AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=300))

        async def close(self):
            pass

    heard: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        heard.append(sp)
        stop.set()

    listener = Listener(
        fp,
        FakeSpeechToText(["đã kết nối lại"]),
        on_speech,
        room_factory=ReconnectRoom,
        now=lambda: T0,
        sleep=no_sleep,
    )
    await listener.run(fp.live.live_id, stop_event=stop)

    assert tokens_seen == ["tok-1", "tok-2"]
    assert fp.media_token_calls == 2
    assert len(heard) == 1


def test_vad_splits_on_silence_and_max_duration():
    vad = VadSegmenter(rms_threshold=300.0, silence_ms=600, max_utterance_s=1.0)
    # 1.2s continuous speech -> cuts at 1.0s max_utterance_s
    assert vad.push(AudioChunk(_pcm(2000, 600), 16000, T0)) is None
    seg = vad.push(AudioChunk(_pcm(2000, 600), 16000, T0 + timedelta(milliseconds=600)))
    assert seg is not None

    # Short speech followed by 600ms silence -> cuts on silence
    assert vad.push(AudioChunk(_pcm(2000, 300), 16000, T0 + timedelta(seconds=2))) is None
    seg2 = vad.push(AudioChunk(_pcm(0, 600), 16000, T0 + timedelta(milliseconds=2300)))
    assert seg2 is not None


async def test_openai_stt_sends_wav_with_vi_language():
    fake_client = AsyncMock()
    fake_client.audio.transcriptions.create = AsyncMock(return_value=type("R", (), {"text": "  năm phẩy năm lít "})())
    stt = OpenAiSpeechToText(api_key="test", model="gpt-transcribe", client=fake_client)
    out = await stt.transcribe(_pcm(1000, 200), 16000)
    assert out == "năm phẩy năm lít"
    kwargs = fake_client.audio.transcriptions.create.call_args.kwargs
    assert kwargs["model"] == "gpt-transcribe"
    assert kwargs["language"] == "vi"
    filename, wav_bytes, content_type = kwargs["file"]
    assert filename == "speech.wav" and content_type == "audio/wav" and wav_bytes[:4] == b"RIFF"


async def test_a_room_that_keeps_failing_is_retried_with_growing_pauses():
    fp = FakePlatform()
    stop = asyncio.Event()
    pauses: list[float] = []

    class BrokenRoom:
        async def connect_and_stream(self, token_info):
            raise ConnectionError("livekit unreachable")
            yield  # pragma: no cover

        async def close(self):
            pass

    async def record(delay):
        pauses.append(delay)
        if len(pauses) == 6:
            stop.set()

    async def on_speech(_):
        pass

    listener = Listener(fp, FakeSpeechToText(), on_speech, room_factory=BrokenRoom, now=lambda: T0, sleep=record)
    await listener.run(fp.live.live_id, stop_event=stop)
    assert pauses == sorted(pauses) and pauses[0] < pauses[-1] <= 5.0


async def test_a_room_that_closes_at_once_without_audio_is_also_backed_off():
    fp = FakePlatform()
    stop = asyncio.Event()
    pauses: list[float] = []

    async def record(delay):
        pauses.append(delay)
        if len(pauses) == 4:
            stop.set()

    async def on_speech(_):
        pass

    listener = Listener(fp, FakeSpeechToText(), on_speech, room_factory=lambda: FakeRoom({}), now=lambda: T0,
                        sleep=record)
    await listener.run(fp.live.live_id, stop_event=stop)
    assert pauses == sorted(pauses) and pauses[0] < pauses[-1]
