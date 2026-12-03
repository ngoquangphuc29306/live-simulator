import array
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from livedeal.listener import AudioChunk, Listener, VadSegmenter
from livedeal.models import CartItem, MediaToken, SellerSpeech, WorldModel
from livedeal.platform_client import PlatformError
from livedeal.stt import FakeSpeechToText, OpenAiSpeechToText, stt_prompt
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


async def test_listener_skips_blank_transcript_between_failure_and_speech():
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
        if not sp.gap:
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
    assert [(s.seq, s.gap, s.gap_reason, s.text) for s in heard] == [
        (1, True, "STT_FAILED", ""),
        (3, False, None, "nồi 5,5 lít"),
    ]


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


def _utterance_chunks(offset_s: float) -> list[AudioChunk]:
    start = T0 + timedelta(seconds=offset_s)
    return [
        AudioChunk(_pcm(2000, 300), 16000, start),
        AudioChunk(_pcm(0, 700), 16000, start + timedelta(milliseconds=300)),
    ]


async def test_seq_follows_audio_order_even_when_stt_is_slow():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    chunks = _utterance_chunks(0) + _utterance_chunks(2) + _utterance_chunks(4)
    stop = asyncio.Event()
    received: list[SellerSpeech] = []
    texts = iter(["một", "hai", "ba"])
    delays = iter([0.06, 0.01, 0.0])

    async def slow_stt(_pcm_bytes: bytes, _sr: int) -> str:
        await asyncio.sleep(next(delays))
        return next(texts)

    async def on_speech(sp: SellerSpeech):
        received.append(sp)
        if len(received) == 3:
            stop.set()

    listener = Listener(
        fp,
        FakeSpeechToText(slow_stt),
        on_speech,
        room_factory=lambda: FakeRoom({host_id: chunks}),
        now=lambda: T0,
        sleep=no_sleep,
    )
    await listener.run(fp.live.live_id, stop_event=stop)
    assert [s.seq for s in received] == [1, 2, 3]
    assert [s.text for s in received] == ["một", "hai", "ba"]
    assert len({s.epoch for s in received}) == 1


async def test_slow_stt_does_not_block_capture():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    stt_started = asyncio.Event()
    release_stt = asyncio.Event()
    captured_all = asyncio.Event()
    t_last_chunk = T0 + timedelta(milliseconds=4300)
    call_idx = 0

    async def blocking_stt(_pcm_bytes: bytes, _sr: int) -> str:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 2:
            stt_started.set()
            await release_stt.wait()
        return f"câu {call_idx}"

    class StreamingRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            # Seg 1 completes immediately, seg 2 blocks in STT, seg 3 captured while seg 2 is stuck
            for ch in _utterance_chunks(0):
                yield AudioChunk(ch.pcm, ch.sample_rate, ch.timestamp, token_info.host_identity)
            await asyncio.sleep(0.02)
            for ch in _utterance_chunks(2):
                yield AudioChunk(ch.pcm, ch.sample_rate, ch.timestamp, token_info.host_identity)
            await asyncio.wait_for(stt_started.wait(), timeout=2.0)
            for ch in _utterance_chunks(4):
                yield AudioChunk(ch.pcm, ch.sample_rate, ch.timestamp, token_info.host_identity)
            captured_all.set()
            await release_stt.wait()

        async def close(self):
            pass

    stop = asyncio.Event()
    received: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        received.append(sp)
        if len(received) == 3:
            stop.set()

    listener = Listener(
        fp,
        FakeSpeechToText(blocking_stt),
        on_speech,
        room_factory=StreamingRoom,
        now=lambda: T0,
        sleep=no_sleep,
    )
    run_task = asyncio.create_task(listener.run(fp.live.live_id, stop_event=stop))
    await asyncio.wait_for(captured_all.wait(), timeout=2.0)
    prog = listener.progress()
    assert set(prog.pending) == {2, 3}
    assert prog.heard_until is not None and prog.heard_until >= t_last_chunk

    release_stt.set()
    await asyncio.wait_for(run_task, timeout=2.0)
    assert [s.seq for s in received] == [1, 2, 3]


async def test_overflow_replaces_oldest_in_place_and_keeps_order():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    stt_blocked = asyncio.Event()
    release_stt = asyncio.Event()
    call_idx = 0

    async def blocking_first_stt(_pcm_bytes: bytes, _sr: int) -> str:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            stt_blocked.set()
            await release_stt.wait()
        return f"seg {call_idx}"

    class BurstRoom:
        async def connect_and_stream(self, token_info: MediaToken):
            for ch in _utterance_chunks(0):
                yield AudioChunk(ch.pcm, ch.sample_rate, ch.timestamp, token_info.host_identity)
            await asyncio.wait_for(stt_blocked.wait(), timeout=2.0)
            for offset in (2, 4, 6):
                for ch in _utterance_chunks(offset):
                    yield AudioChunk(ch.pcm, ch.sample_rate, ch.timestamp, token_info.host_identity)
            release_stt.set()

        async def close(self):
            pass

    stop = asyncio.Event()
    received: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        received.append(sp)
        if len(received) == 4:
            stop.set()

    listener = Listener(
        fp,
        FakeSpeechToText(blocking_first_stt),
        on_speech,
        segment_queue_max=2,
        room_factory=BurstRoom,
        now=lambda: T0,
        sleep=no_sleep,
    )
    await asyncio.wait_for(listener.run(fp.live.live_id, stop_event=stop), timeout=3.0)
    assert [(s.seq, s.gap) for s in received] == [(1, False), (2, True), (3, False), (4, False)]
    assert received[1].gap_reason == "OVERFLOW"


async def test_stt_timeout_becomes_gap_in_place():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    chunks = _utterance_chunks(0) + _utterance_chunks(2)
    call_idx = 0

    async def hanging_first(_pcm_bytes: bytes, _sr: int) -> str:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            await asyncio.sleep(5.0)
        return "năm lít"

    stop = asyncio.Event()
    received: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        received.append(sp)
        if len(received) == 2:
            stop.set()

    listener = Listener(
        fp,
        FakeSpeechToText(hanging_first),
        on_speech,
        stt_timeout_s=0.05,
        room_factory=lambda: FakeRoom({host_id: chunks}),
        now=lambda: T0,
        sleep=no_sleep,
    )
    await asyncio.wait_for(listener.run(fp.live.live_id, stop_event=stop), timeout=2.0)
    assert received[0].gap is True and received[0].gap_reason == "STT_TIMEOUT" and received[0].seq == 1
    assert received[1].gap is False and received[1].seq == 2 and received[1].text == "năm lít"


async def test_punctuation_only_transcript_does_not_emit_or_leave_pending_audio():
    fp = FakePlatform()
    host_id = (await fp.get_media_token(fp.live.live_id)).host_identity
    fp.media_token_calls = 0

    chunks = _utterance_chunks(0) + _utterance_chunks(2)
    stop = asyncio.Event()
    received: list[SellerSpeech] = []

    async def on_speech(sp: SellerSpeech):
        received.append(sp)

    stt = FakeSpeechToText([RuntimeError("boom"), "..."])
    listener = Listener(
        fp,
        stt,
        on_speech,
        room_factory=lambda: FakeRoom({host_id: chunks}),
        now=lambda: T0,
        sleep=lambda _: stop.set() or no_sleep(0),
    )
    await listener.run(fp.live.live_id, stop_event=stop)
    assert [(s.seq, s.gap_reason) for s in received] == [(1, "STT_FAILED")]
    assert listener.progress().gaps == 1
    assert listener.progress().pending == {}


def test_click_does_not_pass_vad_on_silence_or_flush():
    vad = VadSegmenter()
    click = AudioChunk(_pcm(2500, 20), 16000, T0)
    silence = AudioChunk(_pcm(0, 700), 16000, T0 + timedelta(milliseconds=20))
    assert vad.push(click) is None
    assert vad.push(silence) is None
    assert vad.push(click) is None
    assert vad.flush() is None
    assert vad.push(AudioChunk(_pcm(2200, 250), 16000, T0 + timedelta(seconds=1))) is None
    assert vad.flush() is not None


async def test_openai_stt_sends_prompt_when_given():
    fake_client = AsyncMock()
    fake_client.audio.transcriptions.create = AsyncMock(return_value=type("R", (), {"text": "5,5 lít"})())
    stt = OpenAiSpeechToText(api_key="test", model="gpt-transcribe", client=fake_client)
    out = await stt.transcribe(_pcm(1000, 200), 16000, prompt="Nồi AF-500; lít, ml")
    assert out == "5,5 lít"
    kwargs = fake_client.audio.transcriptions.create.call_args.kwargs
    assert kwargs["prompt"] == "Nồi AF-500; lít, ml"


def test_stt_prompt_has_names_and_units_and_no_prices():
    items = [
        CartItem(
            live_product_id=f"lp_{i}",
            product_id=f"p_{i}",
            name=f"Nồi chiên AF-{i}",
            price=1_590_000 + i * 10_000,
            original_price=1_890_000,
            stock=5,
            is_pinned=(i == 1),
            version=1,
        )
        for i in range(1, 13)
    ]
    world = WorldModel(cart={i.live_product_id: i for i in items}, pinned="lp_1")
    p = stt_prompt(world)
    assert p is not None
    assert len(p) <= 200
    assert "Nồi chiên AF-1" in p
    assert "lít, ml, W, kg, tháng, bảo hành" in p
    assert "1590000" not in p and "1.590.000" not in p and "1890000" not in p
    assert stt_prompt(WorldModel()) is None
