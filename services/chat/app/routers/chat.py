"""Model listing and the streaming chat endpoint.

``POST /api/chat/stream`` answers with Server-Sent Events. Every event is a
``data:`` line carrying JSON; the kind is either a ``delta`` key (token text,
with ``"thinking": true`` for reasoning output) or a ``type`` key:

    {"type": "session", "session": {...}, "user_message_id": "..."}
    {"type": "model_info", "model": "qwen3.5:4b"}
    {"delta": "Hel"}                   {"delta": "hmm", "thinking": true}
    {"type": "metrics", ...}           {"type": "message_saved", "id": "..."}
    {"type": "title", "title": "..."}  data: [DONE]

Failures are sent as ``event: error`` followed by ``data: {"error", "status"}``.
Closing the connection (the Stop button) cancels generation; whatever was
produced so far is kept and marked as stopped.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import AsyncIterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import config, ollama, options, titles
from ..database import ChatMessage, ChatSession, SessionLocal, new_id, utcnow

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])


class GenerationOptions(BaseModel):
    """Overrides from the Settings tab of the model picker. Anything left out
    -- or out of range -- falls back to the environment default."""

    num_ctx: int | None = None
    num_gpu: int | None = None
    num_predict: int | None = None
    temperature: float | None = None
    keep_alive: str | None = Field(default=None, max_length=16)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=200_000)
    session_id: str | None = None
    model: str | None = Field(default=None, max_length=200)
    options: GenerationOptions | None = None


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _sse_error(message: str, status: int) -> str:
    return f"event: error\ndata: {json.dumps({'error': message, 'status': status})}\n\n"


@router.get("/models")
async def models():
    """Pulled Ollama models plus the configured default for new chats."""
    try:
        available = await ollama.list_models()
    except ollama.OllamaError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"models": available, "default": config.DEFAULT_MODEL}


@router.get("/config")
def get_config():
    """Defaults and accepted ranges for the settings the browser can override."""
    return {
        "default_model": config.DEFAULT_MODEL,
        "system_prompt": bool(config.SYSTEM_PROMPT),
        "defaults": options.defaults().public(),
        "limits": {name: {"min": lo, "max": hi} for name, (lo, hi) in options.LIMITS.items()},
        "keep_alive_choices": options.KEEP_ALIVE_CHOICES,
    }


def _store_assistant(session_id: str, content: str, meta: dict) -> str | None:
    """Persist the assistant reply (or the partial one). Returns the row id."""
    if not content.strip() and not meta.get("thinking"):
        return None
    db = SessionLocal()
    try:
        sess = db.get(ChatSession, session_id)
        if not sess:
            return None
        msg = ChatMessage(id=new_id(), session_id=session_id, role="assistant",
                          content=content, meta=json.dumps(meta, ensure_ascii=False))
        db.add(msg)
        sess.message_count = (sess.message_count or 0) + 1
        sess.last_message_at = utcnow()
        db.commit()
        return msg.id
    finally:
        db.close()


def _set_title(session_id: str, title: str) -> bool:
    db = SessionLocal()
    try:
        sess = db.get(ChatSession, session_id)
        if not sess or sess.titled:
            return False
        sess.name = title
        sess.titled = True
        db.commit()
        return True
    finally:
        db.close()


@router.post("/chat/stream")
async def chat_stream(body: ChatRequest):
    text = body.message.strip()
    if not text:
        raise HTTPException(422, "Message is empty")

    # Everything that can fail with a normal HTTP error happens before the
    # stream starts: the browser then gets a status code instead of a broken SSE.
    db = SessionLocal()
    try:
        if body.session_id:
            sess = db.get(ChatSession, body.session_id)
            if not sess:
                raise HTTPException(404, "Session not found")
        else:
            sess = ChatSession(id=new_id(), name="", model=(body.model or "").strip() or config.DEFAULT_MODEL)
            db.add(sess)
        if body.model and body.model.strip() and body.model.strip() != sess.model:
            sess.model = body.model.strip()
        if not sess.name:
            sess.name = titles.placeholder_title(text)

        history = [{"role": m.role, "content": m.content} for m in sess.messages if m.content]
        needs_title = not sess.titled and not any(m.role == "assistant" for m in sess.messages)
        first_user_message = next((m.content for m in sess.messages if m.role == "user"), text)

        user_msg = ChatMessage(id=new_id(), session_id=sess.id, role="user", content=text, meta="{}")
        db.add(user_msg)
        sess.message_count = (sess.message_count or 0) + 1
        sess.last_message_at = utcnow()
        db.commit()
        db.refresh(sess)
        session_public = sess.public()
        session_id, model, user_message_id = sess.id, sess.model, user_msg.id
    finally:
        db.close()

    opts = options.resolve(body.options.model_dump() if body.options else None)
    system = [{"role": "system", "content": config.SYSTEM_PROMPT}] if config.SYSTEM_PROMPT else []
    messages, dropped = ollama.trim_for_context(system, history, {"role": "user", "content": text},
                                                opts.context_length, config.RESERVE_TOKENS)
    if dropped:
        log.info("session %s: dropped %d old message(s) to fit the context window", session_id, dropped)

    async def generate() -> AsyncIterator[str]:
        content_parts: list[str] = []
        thinking_parts: list[str] = []
        started = time.monotonic()
        think_started: float | None = None
        think_ended: float | None = None
        meta: dict = {"model": model, "options": opts.public()}
        saved = False

        def save(extra: dict) -> str | None:
            nonlocal saved
            if saved:
                return None
            saved = True
            thinking = "".join(thinking_parts)
            if thinking:
                meta["thinking"] = thinking
                end = think_ended if think_ended is not None else time.monotonic()
                meta["thinking_time"] = round(end - (think_started or started), 1)
            meta.update(extra)
            return _store_assistant(session_id, "".join(content_parts), meta)

        yield _sse({"type": "session", "session": session_public, "user_message_id": user_message_id})
        yield _sse({"type": "model_info", "model": model})
        try:
            think = True if await ollama.supports_thinking(model) else None
            async for ev in ollama.stream_chat(model, messages, think=think, opts=opts):
                if ev.get("done"):
                    elapsed = time.monotonic() - started
                    out_tokens = ev.get("completion_tokens") or 0
                    eval_ns = ev.get("eval_duration_ns") or 0
                    metrics = {
                        "prompt_tokens": ev.get("prompt_tokens"),
                        "completion_tokens": out_tokens,
                        "tokens_per_second": round(out_tokens / (eval_ns / 1e9), 1) if eval_ns and out_tokens else None,
                        "response_time": round(elapsed, 1),
                        "done_reason": ev.get("done_reason"),
                    }
                    msg_id = save({"metrics": metrics})
                    yield _sse({"type": "metrics", **metrics})
                    if msg_id:
                        yield _sse({"type": "message_saved", "id": msg_id})
                    break
                if ev.get("thinking"):
                    if think_started is None:
                        think_started = time.monotonic()
                    thinking_parts.append(ev["delta"])
                    yield _sse({"delta": ev["delta"], "thinking": True})
                else:
                    if think_started is not None and think_ended is None:
                        think_ended = time.monotonic()
                    content_parts.append(ev["delta"])
                    yield _sse({"delta": ev["delta"]})
            else:
                # Stream ended without a done marker: treat as cut short.
                msg_id = save({"stopped": True})
                if msg_id:
                    yield _sse({"type": "message_saved", "id": msg_id})

            if needs_title and content_parts:
                title = await titles.generate_title(first_user_message)
                if title and _set_title(session_id, title):
                    yield _sse({"type": "title", "session_id": session_id, "title": title})
        except ollama.OllamaError as exc:
            log.warning("session %s: %s", session_id, exc)
            save({"error": str(exc), "stopped": True})
            yield _sse_error(str(exc), exc.status)
        except asyncio.CancelledError:
            # Client went away (Stop button or closed tab). Keep the partial reply.
            save({"stopped": True})
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("session %s: unexpected error while streaming", session_id)
            save({"error": str(exc), "stopped": True})
            yield _sse_error("Unexpected server error. Check the chat container logs.", 500)
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
