"""Modern OpenRouter Text-to-Speech adapter (with cost/latency-friendly voices).

Endpoint: POST https://openrouter.ai/api/v1/audio/speech (OpenAI-compatible).
Uses Microsoft MAI Voice 2.1 Flash for English/Hindi (cheap, low-latency, gendered
voices) and Gemini 3.8 Flash TTS for Urdu/Arabic (~4x cheaper than ElevenLabs, gendered
voices Puck/Kore, wav converted to mp3 with bundled ffmpeg).
Every call logs only metadata (no text) to /data/maktaba/tts-usage.jsonl so
inference spend can be monitored.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

DEFAULT_URL = "https://openrouter.ai/api/v1/audio/speech"
MODEL_MAP: Dict[str, Dict[str, str]] = {
    "en": {
        "model": "microsoft/mai-voice-2.1-flash",
        "male": "en-US-Ethan:MAI-Voice-2.1-Flash",
        "female": "en-US-Iris:MAI-Voice-2.1-Flash",
        "format": "mp3",
    },
    "hi": {
        "model": "microsoft/mai-voice-2.1-flash",
        "male": "hi-IN-Arjun:MAI-Voice-2.1-Flash",
        "female": "hi-IN-Kavya:MAI-Voice-2.1-Flash",
        "format": "mp3",
    },
    # Gemini 3.8 Flash TTS is ~4x cheaper than ElevenLabs for Urdu/Arabic and
    # provides gendered voices (Puck male / Kore female) with native wav output.
    "ar": {"model": "google/gemini-3.8-flash-tts", "male": "Puck", "female": "Kore", "format": "wav"},
    "ur": {"model": "google/gemini-3.8-flash-tts", "male": "Puck", "female": "Kore", "format": "wav"},
}
# Approximate USD per character (measured from OpenRouter generation costs 2026-12-25).
COST_PER_CHAR = {
    "microsoft/mai-voice-2.1-flash": 0.000015,
    "google/gemini-3.8-flash-tts": 0.0000213,
    "elevenlabs/eleven-v3": 0.00008,
}


class SpeechError(RuntimeError):
    pass


def _key() -> str:
    from maktaba import llm
    key = (os.environ.get("MAKTABA_TTS_API_KEY") or "").strip() or llm.api_key()
    if not key:
        raise SpeechError("OpenRouter API key is missing for modern TTS")
    return key


def voice_for(lang: str, gender: str) -> Dict[str, str]:
    code = (lang or "en").lower()
    if code not in MODEL_MAP:
        code = "en"
    normalized = "female" if str(gender).lower() == "female" else "male"
    entry = MODEL_MAP[code]
    return {
        "lang": code,
        "gender": normalized,
        "model": os.environ.get("MAKTABA_TTS_MODEL") or entry["model"],
        "voice": entry[normalized],
        "format": entry.get("format") or "mp3",
    }


def _cost_for(info: Dict[str, Any], chars: int) -> float:
    rate = COST_PER_CHAR.get(str(info.get("model") or ""), 0.000025)
    return round(rate * chars, 8)


def _usage_path() -> Path:
    return Path(os.environ.get("MAKTABA_TTS_USAGE_LOG", "/data/maktaba/tts-usage.jsonl"))


def _append_usage(row: Dict[str, Any]) -> None:
    path = _usage_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), **row}) + "\n")
    except OSError:
        pass


def _daily_spend() -> float:
    """Dollars reserved since midnight UTC, whether or not the audio was fully delivered."""
    now = time.time()
    day_start = now - now % 86400
    total = 0.0
    try:
        lines = _usage_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0.0
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if float(row.get("ts") or 0) < day_start:
            break
        if row.get("event") in ("reserve", "refund"):
            total += float(row.get("est_cost_usd") or 0)
    return total


_BUDGET_LOCK = threading.Lock()


def _reserve_budget(info: Dict[str, Any], chars: int) -> float:
    """Charge the estimate before calling the provider, so a dropped connection still counts."""
    est = _cost_for(info, chars)
    budget = float(os.environ.get("MAKTABA_TTS_DAILY_BUDGET_USD", "0") or 0)
    with _BUDGET_LOCK:
        if budget > 0 and _daily_spend() + est > budget:
            raise SpeechError(f"daily TTS budget exceeded (${budget:.2f}); falling back")
        _append_usage({"event": "reserve", "est_cost_usd": est})
    return est


def _payload(text: str, lang: str, gender: str, *, stream: bool = False) -> Dict[str, Any]:
    info = voice_for(lang, gender)
    body: Dict[str, Any] = {
        "model": info["model"],
        "input": text,
        "voice": info["voice"],
        "response_format": info.get("format") or "mp3",
    }
    if stream:
        body["stream_format"] = "audio"
    return body


def _log_usage(info: Dict[str, Any], chars: int, out_bytes: int, ok: bool, elapsed: float, est_cost: float) -> None:
    _append_usage({
        "event": "result", "provider": "openrouter", "model": info.get("model"),
        "lang": info.get("lang"), "gender": info.get("gender"), "voice": info.get("voice"),
        "chars": int(chars), "bytes": int(out_bytes), "ok": bool(ok), "elapsed": round(elapsed, 2),
        "est_cost_usd": est_cost,
    })


def synthesize(text: str, lang: str, gender: str, out_path: str) -> Dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        raise SpeechError("text is required")
    cleaned = text.strip()
    max_chars = int(os.environ.get("MAKTABA_TTS_MAX_CHARS", "5000"))
    if len(cleaned) > max_chars:
        raise SpeechError(f"text too long for TTS ({len(cleaned)} > {max_chars} characters)")
    info = voice_for(lang, gender)
    body = _payload(cleaned, lang, gender)
    out = Path(out_path)
    if out.exists() and out.is_dir():
        raise SpeechError(f"output path is a directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    url = (os.environ.get("MAKTABA_TTS_URL") or DEFAULT_URL).strip()
    key = _key()
    req = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    est_cost = _reserve_budget(info, len(cleaned))
    t0 = time.time()
    fmt = info.get("format") or "mp3"
    tmp = out.with_name(out.name + f".{os.getpid()}.tmp" + ("." + fmt if fmt != "mp3" else ""))
    try:
        with urllib.request.urlopen(req, timeout=float(os.environ.get("MAKTABA_TTS_TIMEOUT", "120"))) as resp:
            ctype = resp.headers.get("Content-Type") or ""
            if ctype.startswith("application/json"):
                detail = resp.read().decode("utf-8", "replace")[:400]
                raise SpeechError(f"TTS API returned JSON instead of audio: {detail}")
            total = 0
            with tmp.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    total += len(chunk)
            if total <= 0:
                raise SpeechError("TTS API returned empty audio")
        if fmt == "mp3":
            os.replace(tmp, out)
        else:
            # Convert wav to mp3 with the bundled ffmpeg binary.
            import subprocess
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
            conv = subprocess.run(
                [ff, "-y", "-i", str(tmp), "-codec:a", "libmp3lame", "-qscale:a", "4", str(out)],
                capture_output=True, text=True, timeout=60,
            )
            if conv.returncode != 0 or not out.is_file() or out.stat().st_size <= 0:
                raise SpeechError(f"audio conversion failed: {conv.stderr[-200:]}")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            total = out.stat().st_size
        _log_usage(info, len(cleaned), total, True, time.time() - t0, est_cost)
        return {
            "path": str(out), "voice": info["voice"], "gender": info["gender"], "lang": info["lang"],
            "chars": len(cleaned), "bytes": total, "model": info["model"], "provider": "openrouter",
            "est_cost_usd": est_cost,
        }
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        _append_usage({"event": "refund", "est_cost_usd": -est_cost})
        _log_usage(info, len(cleaned), 0, False, time.time() - t0, est_cost)
        raise SpeechError(f"TTS HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        _log_usage(info, len(cleaned), 0, False, time.time() - t0, est_cost)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(exc, SpeechError):
            raise
        raise SpeechError(f"TTS failed: {type(exc).__name__}: {exc}") from exc


def stream_speech(text: str, lang: str, gender: str) -> Iterator[bytes]:
    """Yield MP3 bytes from OpenRouter's streaming speech endpoint."""
    if not isinstance(text, str) or not text.strip():
        raise SpeechError("text is required")
    cleaned = text.strip()
    max_chars = int(os.environ.get("MAKTABA_TTS_MAX_CHARS", "5000"))
    if len(cleaned) > max_chars:
        raise SpeechError(f"text too long for TTS ({len(cleaned)} > {max_chars} characters)")
    info = voice_for(lang, gender)
    body = _payload(cleaned, lang, gender, stream=True)
    url = (os.environ.get("MAKTABA_TTS_URL") or DEFAULT_URL).strip()
    key = _key()
    req = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    est_cost = _reserve_budget(info, len(cleaned))
    t0 = time.time()
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=float(os.environ.get("MAKTABA_TTS_TIMEOUT", "120"))) as resp:
            ctype = resp.headers.get("Content-Type") or ""
            if ctype.startswith("application/json"):
                detail = resp.read().decode("utf-8", "replace")[:400]
                raise SpeechError(f"TTS API returned JSON instead of audio: {detail}")
            while True:
                chunk = resp.read(16384)
                if not chunk:
                    break
                total += len(chunk)
                yield chunk
        _log_usage(info, len(cleaned), total, True, time.time() - t0, est_cost)
    except Exception as exc:
        if isinstance(exc, urllib.error.HTTPError):
            _append_usage({"event": "refund", "est_cost_usd": -est_cost})
        _log_usage(info, len(cleaned), total, False, time.time() - t0, est_cost)
        if isinstance(exc, SpeechError):
            raise
        raise SpeechError(f"TTS stream failed: {type(exc).__name__}: {exc}") from exc


def stream_mime(lang: str, gender: str) -> str:
    info = voice_for(lang, gender)
    return "audio/wav" if (info.get("format") or "mp3") == "wav" else "audio/mpeg"
