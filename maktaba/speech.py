"""Modern OpenRouter Text-to-Speech adapter (with cost/latency-friendly voices).

Endpoint: POST https://openrouter.ai/api/v1/audio/speech (OpenAI-compatible).
Uses Microsoft MAI Voice 2.1 Flash for English/Hindi (cheap, low-latency, gendered
voices) and ElevenLabs Eleven v3 for Urdu/Arabic (70+ languages, gendered voices).
Every call logs only metadata (no text) to /data/maktaba/tts-usage.jsonl so
inference spend can be monitored.
"""
from __future__ import annotations

import json
import os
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
    },
    "hi": {
        "model": "microsoft/mai-voice-2.1-flash",
        "male": "hi-IN-Arjun:MAI-Voice-2.1-Flash",
        "female": "hi-IN-Kavya:MAI-Voice-2.1-Flash",
    },
    "ar": {"model": "elevenlabs/eleven-v3", "male": "george", "female": "sarah"},
    "ur": {"model": "elevenlabs/eleven-v3", "male": "george", "female": "sarah"},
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
    }


def _payload(text: str, lang: str, gender: str, *, stream: bool = False) -> Dict[str, Any]:
    info = voice_for(lang, gender)
    body: Dict[str, Any] = {
        "model": info["model"],
        "input": text,
        "voice": info["voice"],
        "response_format": "mp3",
    }
    if stream:
        body["stream_format"] = "audio"
    return body


def _log_usage(info: Dict[str, Any], chars: int, out_bytes: int, ok: bool, elapsed: float) -> None:
    path = Path(os.environ.get("MAKTABA_TTS_USAGE_LOG", "/data/maktaba/tts-usage.jsonl"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": time.time(), "provider": "openrouter", "model": info.get("model"),
                "lang": info.get("lang"), "gender": info.get("gender"), "voice": info.get("voice"),
                "chars": int(chars), "bytes": int(out_bytes), "ok": bool(ok), "elapsed": round(elapsed, 2),
            }) + "\n")
    except OSError:
        pass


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
    t0 = time.time()
    tmp = out.with_name(out.name + f".{os.getpid()}.tmp")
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
        os.replace(tmp, out)
        _log_usage(info, len(cleaned), total, True, time.time() - t0)
        return {
            "path": str(out), "voice": info["voice"], "gender": info["gender"], "lang": info["lang"],
            "chars": len(cleaned), "bytes": total, "model": info["model"], "provider": "openrouter",
        }
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        _log_usage(info, len(cleaned), 0, False, time.time() - t0)
        raise SpeechError(f"TTS HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        _log_usage(info, len(cleaned), 0, False, time.time() - t0)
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
        _log_usage(info, len(cleaned), total, True, time.time() - t0)
    except Exception as exc:
        _log_usage(info, len(cleaned), total, False, time.time() - t0)
        if isinstance(exc, SpeechError):
            raise
        raise SpeechError(f"TTS stream failed: {type(exc).__name__}: {exc}") from exc
