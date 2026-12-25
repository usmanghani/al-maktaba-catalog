"""Small OpenRouter chat/tool-call client used by the assistant and media tools."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_KEY_FILE = "/data/maktaba/secrets/openrouter.key"
DEFAULT_MODEL = os.environ.get("MAKTABA_AGENT_MODEL", "deepseek/deepseek-v4.1-flash-1214")


class LLMError(RuntimeError):
    pass


def api_key() -> str:
    val = (os.environ.get("OPENROUTER_API_KEY") or os.environ.get("MAKTABA_AGENT_API_KEY") or "").strip()
    if val:
        return val
    try:
        return Path(os.environ.get("MAKTABA_LLM_KEY_FILE", DEFAULT_KEY_FILE)).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def available() -> bool:
    return bool(api_key())


def chat_completion(
    messages: List[Dict[str, Any]],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    model: Optional[str] = None,
    max_tokens: int = 1400,
    temperature: float = 0.2,
    timeout: float = 90.0,
) -> Dict[str, Any]:
    """Call OpenRouter and return {'content': str, 'tool_calls': list, 'model': str}."""
    key = api_key()
    if not key:
        raise LLMError("OpenRouter API key is not configured")
    body: Dict[str, Any] = {
        "model": model or os.environ.get("MAKTABA_AGENT_MODEL") or DEFAULT_MODEL,
        "messages": messages,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    url = (os.environ.get("MAKTABA_LLM_URL") or DEFAULT_URL).strip()
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "HTTP-Referer": os.environ.get("MAKTABA_PUBLIC_BASE_URL", "https://maktaba.stream"),
            "X-Title": "Al-Maktaba Assistant",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        raise LLMError(f"OpenRouter HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise LLMError(f"OpenRouter request failed: {type(exc).__name__}: {exc}") from exc
    choices = data.get("choices") or []
    if not choices:
        raise LLMError("OpenRouter returned no choices")
    message = choices[0].get("message") or {}
    return {
        "content": str(message.get("content") or ""),
        "tool_calls": message.get("tool_calls") or [],
        "model": data.get("model") or body["model"],
    }


def complete_text(system: str, user: str, *, max_tokens: int = 1600) -> str:
    result = chat_completion(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        max_tokens=max_tokens,
        temperature=0.2,
    )
    text = (result.get("content") or "").strip()
    if not text:
        raise LLMError("OpenRouter returned an empty response")
    return text
