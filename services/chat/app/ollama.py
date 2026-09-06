"""Thin async client for the Ollama HTTP API.

Only two endpoints are used: ``/api/tags`` to list the pulled models and
``/api/chat`` for generation. ``/api/show`` is probed once per model to learn
whether it can think, so the ``think`` flag is only sent where it is accepted
(Ollama rejects it for models without that capability).
"""
from __future__ import annotations

import json
import logging
from typing import AsyncIterator

import httpx

from . import config, options

log = logging.getLogger(__name__)


class OllamaError(Exception):
    """Raised for any failure talking to Ollama. ``status`` is an HTTP-ish code
    the browser can show: 503 unreachable, 504 timed out, 502 bad answer."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=config.CONNECT_TIMEOUT_S, read=config.READ_TIMEOUT_S, write=30.0, pool=10.0)


def _friendly(exc: Exception) -> OllamaError:
    if isinstance(exc, httpx.ConnectError):
        return OllamaError(f"Cannot reach Ollama at {config.OLLAMA_URL}. Is the container running?", 503)
    if isinstance(exc, httpx.TimeoutException):
        return OllamaError("Ollama did not answer in time. The model may still be loading.", 504)
    if isinstance(exc, httpx.HTTPStatusError):
        detail = ""
        try:
            detail = exc.response.json().get("error", "")
        except Exception:
            detail = exc.response.text[:300]
        return OllamaError(f"Ollama returned {exc.response.status_code}: {detail or 'unknown error'}", exc.response.status_code)
    if isinstance(exc, httpx.HTTPError):
        return OllamaError(f"Network error talking to Ollama: {exc}", 502)
    return OllamaError(str(exc) or exc.__class__.__name__, 502)


# ── Models ──

_capabilities: dict[str, set[str]] = {}


async def list_models() -> list[dict]:
    """Pulled models, newest first, with the fields the picker shows."""
    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            r = await client.get(f"{config.OLLAMA_URL}/api/tags")
            r.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _friendly(exc) from exc
    models = []
    for m in r.json().get("models", []):
        details = m.get("details") or {}
        models.append({
            "name": m.get("name") or m.get("model"),
            "size": m.get("size"),
            "parameter_size": details.get("parameter_size"),
            "quantization": details.get("quantization_level"),
            "family": details.get("family"),
            "modified_at": m.get("modified_at"),
        })
    models.sort(key=lambda m: m["name"] or "")
    return models


async def capabilities(model: str) -> set[str]:
    """Capability tags from ``/api/show`` (``completion``, ``thinking``, ``vision``...)."""
    cached = _capabilities.get(model)
    if cached is not None:
        return cached
    caps: set[str] = set()
    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            r = await client.post(f"{config.OLLAMA_URL}/api/show", json={"model": model})
            if r.status_code == 200:
                caps = set(r.json().get("capabilities") or [])
                _capabilities[model] = caps
    except httpx.HTTPError as exc:
        log.debug("capabilities probe for %s failed: %s", model, exc)
    return caps


async def supports_thinking(model: str) -> bool:
    return "thinking" in await capabilities(model)


# ── Generation ──

def _payload(model: str, messages: list[dict], *, stream: bool, think: bool | None,
             opts: options.GenOptions) -> dict:
    payload: dict = {"model": model, "messages": messages, "stream": stream}
    generation = opts.ollama_options()
    if generation:
        payload["options"] = generation
    if think is not None:
        payload["think"] = think
    if opts.keep_alive:
        payload["keep_alive"] = opts.keep_alive
    return payload


class ThinkTagSplitter:
    """Route ``<think>...</think>`` blocks embedded in plain content to the
    thinking channel. Ollama separates thinking natively when ``think`` is on,
    but some models emit the literal tags anyway; this catches those. Works
    across chunk boundaries by holding back a suffix that could be a partial tag.
    """

    OPEN = "<think>"
    CLOSE = "</think>"

    def __init__(self) -> None:
        self.in_think = False
        self.started = False
        self._buf = ""

    def feed(self, text: str) -> list[tuple[str, bool]]:
        out: list[tuple[str, bool]] = []
        self._buf += text
        if not self.started:
            stripped = self._buf.lstrip()
            if not stripped:
                return out
            # A headless "</think>" first (some Qwen builds) means we were thinking.
            if stripped.lower().startswith(self.CLOSE):
                self.in_think = True
            self.started = True
        while self._buf:
            tag = self.CLOSE if self.in_think else self.OPEN
            idx = self._buf.lower().find(tag)
            if idx >= 0:
                if idx:
                    out.append((self._buf[:idx], self.in_think))
                self._buf = self._buf[idx + len(tag):]
                if self.in_think:
                    # Drop the newline models put right after </think>.
                    self._buf = self._buf.lstrip("\n")
                self.in_think = not self.in_think
                continue
            # No full tag: emit everything except a tail that could start one.
            keep = 0
            for n in range(min(len(tag) - 1, len(self._buf)), 0, -1):
                if tag.startswith(self._buf[-n:].lower()):
                    keep = n
                    break
            emit, self._buf = self._buf[:len(self._buf) - keep], self._buf[len(self._buf) - keep:]
            if emit:
                out.append((emit, self.in_think))
            break
        return out

    def flush(self) -> list[tuple[str, bool]]:
        out = [(self._buf, self.in_think)] if self._buf else []
        self._buf = ""
        return out


async def stream_chat(model: str, messages: list[dict], *, think: bool | None,
                      opts: options.GenOptions) -> AsyncIterator[dict]:
    """Yield ``{"delta": str, "thinking": bool}`` per token and finally
    ``{"done": True, ...usage}``. Raises :class:`OllamaError` on failure."""
    payload = _payload(model, messages, stream=True, think=think, opts=opts)
    splitter = ThinkTagSplitter()
    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            async with client.stream("POST", f"{config.OLLAMA_URL}/api/chat", json=payload) as r:
                if r.status_code != 200:
                    await r.aread()
                    raise httpx.HTTPStatusError("bad status", request=r.request, response=r)
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        j = json.loads(line)
                    except ValueError:
                        log.warning("unparseable ollama line: %r", line[:200])
                        continue
                    if j.get("error"):
                        raise OllamaError(f"Ollama error: {j['error']}", 502)
                    msg = j.get("message") or {}
                    thinking = msg.get("thinking") or ""
                    if thinking:
                        yield {"delta": thinking, "thinking": True}
                    content = msg.get("content") or ""
                    if content:
                        for part, is_think in splitter.feed(content):
                            yield {"delta": part, "thinking": is_think}
                    if j.get("done"):
                        for part, is_think in splitter.flush():
                            yield {"delta": part, "thinking": is_think}
                        yield {
                            "done": True,
                            "done_reason": j.get("done_reason"),
                            "prompt_tokens": j.get("prompt_eval_count"),
                            "completion_tokens": j.get("eval_count"),
                            "eval_duration_ns": j.get("eval_duration"),
                            "total_duration_ns": j.get("total_duration"),
                            "load_duration_ns": j.get("load_duration"),
                        }
                        return
    except OllamaError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _friendly(exc) from exc


async def chat_once(model: str, messages: list[dict], *, think: bool | None,
                    opts: options.GenOptions) -> str:
    """Non-streaming completion; returns the reply text with thinking removed."""
    payload = _payload(model, messages, stream=False, think=think, opts=opts)
    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            r = await client.post(f"{config.OLLAMA_URL}/api/chat", json=payload)
            r.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _friendly(exc) from exc
    content = (r.json().get("message") or {}).get("content") or ""
    splitter = ThinkTagSplitter()
    parts = splitter.feed(content) + splitter.flush()
    return "".join(text for text, is_think in parts if not is_think).strip()


# ── Context budgeting ──

def estimate_tokens(messages: list[dict]) -> int:
    """Rough token count: 0.3 tokens per character plus per-message overhead.
    Deliberately pessimistic, since chars/4 undercounts for BPE tokenizers."""
    return sum(int(len(m.get("content") or "") * 0.3) + 4 for m in messages)


def trim_for_context(system: list[dict], history: list[dict], current: dict,
                     context_length: int, reserve: int) -> tuple[list[dict], int]:
    """Drop the oldest history turns until everything fits in the window.

    The system prompt and the current user turn are never dropped. If the
    current turn alone does not fit it is truncated with a visible notice, so
    the model at least sees that a large paste happened rather than nothing.
    Returns (messages, number_of_history_messages_dropped).
    """
    budget = max(context_length - reserve, 512)
    fixed = estimate_tokens(system + [current])
    if fixed > budget:
        allowed_chars = max(int((budget - estimate_tokens(system) - 4) / 0.3), 200)
        text = current.get("content") or ""
        current = dict(current, content=text[:allowed_chars] + "\n\n[Message truncated to fit the model's context window]")
        return system + [current], len(history)
    kept = list(history)
    dropped = 0
    while kept and fixed + estimate_tokens(kept) > budget:
        kept.pop(0)
        dropped += 1
    # Never start the visible history on an assistant turn.
    while kept and kept[0].get("role") == "assistant":
        kept.pop(0)
        dropped += 1
    return system + kept + [current], dropped
