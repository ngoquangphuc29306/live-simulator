"""Speech-to-text abstraction and OpenAI gpt-transcribe implementation (spec 3.2, 8.10)."""
import inspect
import io
import wave
from collections.abc import Callable
from typing import Any, Protocol

from openai import AsyncOpenAI

from livedeal.config import Settings
from livedeal.models import WorldModel

_STT_UNITS_HINT = "lít, ml, W, kg, tháng, bảo hành"


class SpeechToText(Protocol):
    async def transcribe(self, pcm: bytes, sample_rate: int, *, prompt: str | None = None) -> str: ...


def stt_prompt(world: WorldModel | None, *, max_items: int = 10, max_chars: int = 200) -> str | None:
    """Builds a compact Vietnamese vocabulary hint (item names + spec units, never prices) for STT."""
    if world is None or not world.cart:
        return None
    items = list(world.cart.values())
    items.sort(key=lambda i: (0 if i.live_product_id == world.pinned else 1, i.name))
    names: list[str] = []
    for item in items[:max_items]:
        clean = " ".join(item.name.split()).strip()
        if not clean:
            continue
        candidate_names = [*names, clean]
        candidate = ", ".join(candidate_names) + "; " + _STT_UNITS_HINT
        if len(candidate) <= max_chars:
            names = candidate_names
        else:
            break
    if not names:
        return _STT_UNITS_HINT[:max_chars]
    return ", ".join(names) + "; " + _STT_UNITS_HINT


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

    async def transcribe(self, pcm: bytes, sample_rate: int, *, prompt: str | None = None) -> str:
        wav_bytes = pcm16_to_wav(pcm, sample_rate)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "file": ("speech.wav", wav_bytes, "audio/wav"),
            "language": "vi",
        }
        if prompt:
            kwargs["prompt"] = prompt
        resp = await self._client.audio.transcriptions.create(**kwargs)
        return (getattr(resp, "text", "") or "").strip()


class FakeSpeechToText:
    """Deterministic STT fake for unit and runtime tests."""

    def __init__(self, responses: list[str | Exception] | Callable[..., Any] | None = None):
        self._responses = list(responses) if isinstance(responses, list) else responses
        self.calls: list[tuple[bytes, int]] = []
        self.prompts: list[str | None] = []

    async def transcribe(self, pcm: bytes, sample_rate: int, *, prompt: str | None = None) -> str:
        self.calls.append((pcm, sample_rate))
        self.prompts.append(prompt)
        if self._responses is None:
            return ""
        if callable(self._responses):
            res = self._responses(pcm, sample_rate)
            if inspect.isawaitable(res):
                res = await res
            return res
        if not self._responses:
            return ""
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt
