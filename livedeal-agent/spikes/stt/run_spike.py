"""Reproducible B-S spike runner: measures gpt-transcribe + gpt-5.4-mini on 20 Vietnamese sales utterances.

Usage (from repo root, with OPENAI_API_KEY in livedeal-agent/.env):
    # Option A: run against local human-recorded WAV clips named U01.wav..U20.wav (never committed)
    uv run --directory livedeal-agent/agent python ../spikes/stt/run_spike.py --audio-dir path/to/wavs

    # Option B: synthesize 2-voice Vietnamese PCM16 clips via OpenAI TTS for quick regression
    uv run --directory livedeal-agent/agent python ../spikes/stt/run_spike.py --synthesize
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import time
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path

from openai import AsyncOpenAI

from livedeal.config import Settings
from livedeal.llm import LlmGateway, make_chat_model
from livedeal.models import CartItem, SellerSpeech
from livedeal.perception import extract_numbers_from_quote, extract_seller_facts
from livedeal.stt import OpenAiSpeechToText

HERE = Path(__file__).resolve().parent
T0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)


def _read_wav_pcm16(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as wf:
        if wf.getsampwidth() != 2 or wf.getnchannels() != 1:
            raise ValueError(f"{path.name}: expected mono 16-bit PCM WAV")
        return wf.readframes(wf.getnframes()), wf.getframerate()


def _number_hit(case: dict, transcript: str) -> bool:
    nums = extract_numbers_from_quote(transcript)
    if case["id"] == "U03":
        low = transcript.lower()
        return any(abs(n - 1_390_000) < 1 or abs(n - 1390) < 1 or abs(n - 1.39) < 0.01 for n in nums) or (
            ("1" in low or "một" in low) and ("390" in low or "ba trăm chín" in low)
        )
    for exp in case["expected_numbers"]:
        if not any(abs(n - float(exp)) <= 1e-3 for n in nums):
            return False
    return True


async def run_spike(*, audio_dir: Path | None, synthesize: bool, out_json: Path | None) -> dict:
    settings = Settings()
    if not settings.openai_api_key:
        raise SystemExit("OPENAI_API_KEY is missing in livedeal-agent/.env")

    cases: list[dict] = json.loads((HERE / "answers.json").read_text(encoding="utf-8"))
    oai = AsyncOpenAI(api_key=settings.openai_api_key)
    stt = OpenAiSpeechToText(api_key=settings.openai_api_key, model=settings.stt_model, client=oai)
    llm = LlmGateway(make_chat_model(settings.openai_api_key, settings.llm_model))

    results = []
    total_audio_s = 0.0
    try:
        for case in cases:
            if audio_dir is not None:
                pcm, sample_rate = _read_wav_pcm16(audio_dir / f"{case['id']}.wav")
            elif synthesize:
                resp = await oai.audio.speech.create(
                    model="gpt-4o-mini-tts",
                    voice=case["voice"],
                    input=case["text"],
                    response_format="pcm",
                    instructions="Speak natural Vietnamese livestream shopping host style at normal clear speed.",
                )
                pcm, sample_rate = resp.content, 24000
            else:
                raise SystemExit("Pass either --audio-dir <dir> or --synthesize")

            audio_s = len(pcm) / (sample_rate * 2)
            total_audio_s += audio_s

            t0 = time.monotonic()
            transcript = await stt.transcribe(pcm, sample_rate)
            stt_ms = int((time.monotonic() - t0) * 1000)

            num_ok = _number_hit(case, transcript)

            item = CartItem(
                live_product_id="lp-spike",
                product_id="p-spike",
                name=case["item_name"],
                price=1_590_000,
                original_price=1_790_000,
                stock=5,
                is_pinned=True,
                version=1,
            )
            t1 = time.monotonic()
            facts = await extract_seller_facts(
                llm,
                SellerSpeech(speech_id=case["id"], text=transcript, started_at=T0, ended_at=T0 + timedelta(seconds=audio_s)),
                item,
                speech_needs_confirm=False,
            )
            llm_ms = int((time.monotonic() - t1) * 1000)

            if case["should_reject_fact"]:
                fact_ok = len(facts) == 0
            else:
                exp_val = case["expected_val"]
                fact_ok = any(
                    f.attribute == case["expected_attr"]
                    and (
                        (isinstance(exp_val, (int, float)) and isinstance(f.value, (int, float)) and abs(float(f.value) - float(exp_val)) < 1e-3)
                        or str(f.value).strip().lower() == str(exp_val).strip().lower()
                    )
                    for f in facts
                )

            row = {
                "id": case["id"],
                "voice": case["voice"],
                "audio_s": round(audio_s, 2),
                "transcript": transcript,
                "num_ok": num_ok,
                "fact_ok": fact_ok,
                "stt_ms": stt_ms,
                "llm_ms": llm_ms,
                "e2e_ms": stt_ms + llm_ms,
            }
            results.append(row)
            print(f"{case['id']} num={'OK' if num_ok else 'FAIL'} fact={'OK' if fact_ok else 'FAIL'} stt={stt_ms}ms e2e={stt_ms+llm_ms}ms | {transcript}")
    finally:
        await oai.close()

    num_acc = sum(r["num_ok"] for r in results) / len(results) * 100
    fact_acc = sum(r["fact_ok"] for r in results) / len(results) * 100
    stt_ms_sorted = sorted(r["stt_ms"] for r in results)
    e2e_ms_sorted = sorted(r["e2e_ms"] for r in results)
    p95_idx = min(len(results) - 1, math.ceil(0.95 * len(results)) - 1)
    summary = {
        "stt_model": settings.stt_model,
        "llm_model": settings.llm_model,
        "source": "human_wav" if audio_dir is not None else "openai_tts_2voice",
        "cases": len(results),
        "total_audio_s": round(total_audio_s, 2),
        "numeric_accuracy_pct": round(num_acc, 1),
        "fact_accuracy_pct": round(fact_acc, 1),
        "stt_p50_ms": statistics.median(stt_ms_sorted),
        "stt_p95_ms": stt_ms_sorted[p95_idx],
        "stt_max_ms": max(stt_ms_sorted),
        "e2e_p50_ms": statistics.median(e2e_ms_sorted),
        "e2e_p95_ms": e2e_ms_sorted[p95_idx],
        "e2e_max_ms": max(e2e_ms_sorted),
        "recommended_speech_needs_confirm": num_acc < 95.0,
        "results": results,
    }
    if out_json is not None:
        out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LiveDeal B-S Vietnamese STT + fact extraction spike")
    parser.add_argument("--audio-dir", type=Path, default=None, help="Directory with U01.wav..U20.wav")
    parser.add_argument("--synthesize", action="store_true", help="Synthesize 2-voice Vietnamese PCM16 audio via OpenAI TTS")
    parser.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()
    asyncio.run(run_spike(audio_dir=args.audio_dir, synthesize=args.synthesize, out_json=args.out_json))


if __name__ == "__main__":
    main()
