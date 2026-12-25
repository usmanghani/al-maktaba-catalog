"""Small OpenRouter chat/tool-call client used by the assistant and media tools."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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


def _request(body: Dict[str, Any]) -> urllib.request.Request:
    key = api_key()
    if not key:
        raise LLMError("OpenRouter API key is not configured")
    return urllib.request.Request(
        (os.environ.get("MAKTABA_LLM_URL") or DEFAULT_URL).strip(),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": os.environ.get("MAKTABA_PUBLIC_BASE_URL", "https://maktaba.stream"),
            "X-Title": "Al-Maktaba Assistant",
        },
        method="POST",
    )


def stream_chat(
    messages: List[Dict[str, Any]],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    max_tokens: int = 6000,
    reasoning: bool = True,
    timeout: float = 60.0,
    on_reasoning: Callable[[str], None] = lambda _: None,
    on_text: Callable[[str], None] = lambda _: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Dict[str, Any]:
    """Stream one model turn, reporting reasoning and text as they arrive.

    ``max_tokens`` covers hidden reasoning too: a small budget can be spent
    entirely on reasoning and yield an empty answer.
    """
    body: Dict[str, Any] = {
        "model": os.environ.get("MAKTABA_AGENT_MODEL") or DEFAULT_MODEL,
        "messages": messages, "max_tokens": max_tokens, "temperature": 0.2, "stream": True,
        "reasoning": {"effort": "low"} if reasoning else {"enabled": False},
    }
    if tools:
        body["tools"] = tools
    content: List[str] = []
    calls: Dict[int, Dict[str, Any]] = {}
    finish = ""
    try:
        with urllib.request.urlopen(_request(body), timeout=timeout) as resp:
            for raw in resp:
                if cancelled():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[5:])
                if chunk.get("error"):
                    raise LLMError(f"model error: {str(chunk['error'].get('message'))[:300]}")
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                finish = choice.get("finish_reason") or finish
                if delta.get("reasoning"):
                    on_reasoning(str(delta["reasoning"]))
                if delta.get("content"):
                    content.append(str(delta["content"]))
                    on_text(content[-1])
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(int(part.get("index") or 0), {
                        "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    fn = part.get("function") or {}
                    call["id"] = part.get("id") or call["id"]
                    call["function"]["name"] = fn.get("name") or call["function"]["name"]
                    call["function"]["arguments"] += fn.get("arguments") or ""
    except urllib.error.HTTPError as exc:
        raise LLMError(f"OpenRouter HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from exc
    except (OSError, ValueError) as exc:
        raise LLMError(f"OpenRouter request failed: {type(exc).__name__}: {exc}") from exc
    return {"content": "".join(content), "tool_calls": [calls[i] for i in sorted(calls)], "finish_reason": finish}


def complete_text(system: str, user: str, *, max_tokens: int = 4000) -> str:
    result = stream_chat(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        max_tokens=max_tokens, reasoning=False, timeout=90,
    )
    text = result["content"].strip()
    if not text:
        raise LLMError("the model returned an empty response")
    return text
