"""Speech-to-text abstraction and OpenAI gpt-transcribe implementation (spec 3.2, 8.10)."""
import io
import wave
from collections.abc import Callable
from typing import Protocol

from openai import AsyncOpenAI

from livedeal.config import Settings


class SpeechToText(Protocol):
    async def transcribe(self, pcm: bytes, sample_rate: int) -> str: ...


def pcm16_to_wav(pcm: bytes, sample_rate: int, channels: int = 1) -> bytes:
    """Wraps raw signed 16-bit little-endian PCM bytes into an in-memory WAV payload."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class OpenAiSpeechToText:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        client: AsyncOpenAI | None = None,
    ):
        settings = Settings()
        self.model = model or settings.stt_model
        self._client = client or AsyncOpenAI(api_key=api_key or settings.openai_api_key)

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        wav_bytes = pcm16_to_wav(pcm, sample_rate)
        resp = await self._client.audio.transcriptions.create(
            model=self.model,
            file=("speech.wav", wav_bytes, "audio/wav"),
            language="vi",
        )
        return (getattr(resp, "text", "") or "").strip()


class FakeSpeechToText:
    """Deterministic STT fake for unit and runtime tests."""

    def __init__(self, responses: list[str | Exception] | Callable[[bytes, int], str] | None = None):
        self._responses = list(responses) if isinstance(responses, list) else responses
        self.calls: list[tuple[bytes, int]] = []

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        self.calls.append((pcm, sample_rate))
        if self._responses is None:
            return ""
        if callable(self._responses):
            return self._responses(pcm, sample_rate)
        if not self._responses:
            return ""
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt
