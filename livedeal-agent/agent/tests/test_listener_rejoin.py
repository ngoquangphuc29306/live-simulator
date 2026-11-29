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
