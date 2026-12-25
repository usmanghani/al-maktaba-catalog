"""Text-to-speech helpers backed by edge-tts (imported lazily).

Gender is a first-class part of the voice contract: callers resolve an
effective gender (profile cookie wins over an explicit query parameter) and
the voice catalog only ever exposes the voices for that gender.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
from pathlib import Path
from typing import Any, Dict, Optional

# lang -> gender -> edge-tts voice name
VOICE_CATALOG: Dict[str, Dict[str, str]] = {
    "ur": {"male": "ur-PK-AsadNeural", "female": "ur-PK-UzmaNeural"},
    "ar": {"male": "ar-SA-HamedNeural", "female": "ar-SA-ZariyahNeural"},
    "en": {"male": "en-US-GuyNeural", "female": "en-US-AriaNeural"},
    "hi": {"male": "hi-IN-MadhurNeural", "female": "hi-IN-SwaraNeural"},
}

LANGUAGES = tuple(VOICE_CATALOG.keys())
GENDERS = ("male", "female")


def normalize_gender(value: Any) -> str:
    """Return 'male' or 'female'; raise ValueError for anything else."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in GENDERS:
            return cleaned
    raise ValueError("gender must be 'male' or 'female'")


def effective_gender(profile_gender: Any, requested_gender: Any) -> str:
    """Profile preference wins; otherwise request; otherwise 'male'."""
    try:
        return normalize_gender(profile_gender)
    except ValueError:
        pass
    try:
        return normalize_gender(requested_gender)
    except ValueError:
        pass
    return "male"


def resolve_voice(lang: str, gender: str) -> Dict[str, str]:
    """Resolve the voice for a language + gender pair."""
    code = (lang or "").strip().lower() if isinstance(lang, str) else ""
    if code not in VOICE_CATALOG:
        raise ValueError(f"unsupported language: {lang!r}")
    normalized = normalize_gender(gender)
    return {
        "voice": VOICE_CATALOG[code][normalized],
        "gender": normalized,
        "lang": code,
    }


def _run_coroutine(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Already inside an event loop (e.g. an async caller): run on a helper thread.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _synthesize_edge(
    text: str,
    lang: str,
    gender: str,
    out_path: str,
    rate: str = "+0%",
) -> Dict[str, Any]:
    """Synthesize text to an MP3 file using edge-tts (legacy/fallback provider)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    cleaned = text.strip()
    voice_info = resolve_voice(lang, gender)
    normalized_gender = voice_info["gender"]
    code = voice_info["lang"]
    out = Path(out_path)
    if out.exists() and out.is_dir():
        raise ValueError(f"output path is a directory: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)

    try:
        import edge_tts  # lazy: keeps the module importable when edge-tts is absent
    except ImportError as exc:  # pragma: no cover - dependency is installed in prod
        raise RuntimeError("edge-tts is not installed") from exc

    existed_before = out.exists()

    async def _save() -> None:
        communicate = edge_tts.Communicate(cleaned, voice_info["voice"], rate=rate or "+0%")
        await communicate.save(str(out))

    try:
        _run_coroutine(_save())
        if not out.exists() or out.stat().st_size <= 0:
            raise RuntimeError("edge-tts produced no audio")
    except Exception as exc:
        if not existed_before and out.exists():
            try:
                out.unlink()
            except OSError:
                pass
        if isinstance(exc, RuntimeError) and str(exc) == "edge-tts produced no audio":
            raise
        raise RuntimeError(f"TTS synthesis failed: {exc}") from exc

    size = os.path.getsize(out)
    return {
        "path": str(out),
        "voice": voice_info["voice"],
        "gender": normalized_gender,
        "lang": code,
        "chars": len(cleaned),
        "bytes": size,
    }


def synthesize(
    text: str,
    lang: str,
    gender: str,
    out_path: str,
    rate: str = "+0%",
) -> Dict[str, Any]:
    """Synthesize speech using the configured provider (OpenRouter modern TTS default when enabled).

    ``MAKTABA_TTS_PROVIDER=openrouter`` uses OpenRouter's /api/v1/audio/speech
    with gendered modern voices; failures fall back to edge-tts unless
    ``MAKTABA_TTS_FALLBACK_EDGE=0``.
    """
    provider = (os.environ.get("MAKTABA_TTS_PROVIDER") or "edge").strip().lower()
    if provider in ("openrouter", "modern", "gpt"):
        try:
            from maktaba import speech
            result = speech.synthesize(text, lang, gender, out_path)
            return result
        except Exception as exc:
            if (os.environ.get("MAKTABA_TTS_FALLBACK_EDGE") or "1").strip() == "0":
                raise RuntimeError(str(exc)) from exc
            try:
                return _synthesize_edge(text, lang, gender, out_path, rate=rate)
            except Exception as fallback_exc:
                raise RuntimeError(f"modern TTS failed ({exc}); edge-tts fallback failed ({fallback_exc})") from fallback_exc
    return _synthesize_edge(text, lang, gender, out_path, rate=rate)
