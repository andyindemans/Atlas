"""Session naming: an instant placeholder, then a short LLM-generated title."""
from __future__ import annotations

import dataclasses
import logging

from . import config, ollama, options

log = logging.getLogger(__name__)

PLACEHOLDER_PREFIX = "Chat: "
_TITLE_PROMPT = (
    "Generate a short title (3-6 words, no quotes) for a conversation that starts "
    "with this message. Reply with ONLY the title, nothing else. Do NOT include any "
    "thinking, reasoning, or explanation -- just the title."
)


def placeholder_title(message: str) -> str:
    words = " ".join(message.split()[:6])
    if len(words) > 48:
        words = words[:45].rstrip() + "..."
    return PLACEHOLDER_PREFIX + words if words else "Chat"


async def generate_title(first_message: str) -> str | None:
    """Ask the title model for a name. Returns None when it cannot be trusted."""
    model = config.TITLE_MODEL
    messages = [
        {"role": "system", "content": _TITLE_PROMPT},
        {"role": "user", "content": first_message[:500]},
    ]
    # Thinking is switched off where the model allows it, so the answer is quick.
    # Where it is not, leave enough room for the model to think and still answer.
    think = False if await ollama.supports_thinking(model) else None
    # Titles ignore the user's chat settings apart from where the model runs:
    # they are a fixed, short, low-temperature call.
    opts = dataclasses.replace(options.defaults(), temperature=0.3,
                               num_predict=60 if think is False else 2048)
    try:
        title = await ollama.chat_once(model, messages, think=think, opts=opts)
    except ollama.OllamaError as exc:
        log.warning("title generation failed: %s", exc)
        return None
    title = title.strip().strip("\"'`*#").strip()
    title = title.splitlines()[0].strip() if title else ""
    if title.lower().startswith("title:"):
        title = title[6:].strip()
    if not title or len(title) > 80:
        return None
    return title
