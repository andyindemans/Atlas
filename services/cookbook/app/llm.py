"""The calls to the local Ollama model.

The model does three small jobs, each answered as schema-constrained JSON:
reading the household's note, choosing recipe numbers from a list that code
prepared, and suggesting a Dutch search term for an ingredient the dictionary
does not know. It never filters recipes, counts, or writes text the page
shows. Every failure surfaces as ``LLMError`` so the caller can carry on with
plain rules.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx

from . import config

logger = logging.getLogger(__name__)

# The same context size and thread count as the overview service: another
# value makes Ollama reload the model between the two services' calls.
NUM_CTX = 4096
_CHARS_PER_TOKEN = 3.0     # measured: 3.2 on the menu prompt, 4.6 on the note prompt; low is the safe side
_CTX_MARGIN = 96

# Read timeouts per kind of call (seconds), from measurements at 4 threads
# with room for waiting behind another service's call.
_TIMEOUT_NOTE = 120
_TIMEOUT_WEEK = 300
_TIMEOUT_DAY = 120
_TIMEOUT_TERMS = 120

# Ollama runs one request at a time; queueing here keeps our own calls in
# order and their timeouts honest.
_lock = asyncio.Lock()


class LLMError(Exception):
    """The model could not be used. The message completes "because ...".

    ``invalid`` is True when the model answered but the answer is unusable
    (worth one more try); False when it could not be reached or timed out.
    """

    def __init__(self, message: str, *, invalid: bool = False) -> None:
        super().__init__(message)
        self.invalid = invalid


# ── The call ─────────────────────────────────────────────────────────────────

def estimate_tokens(prompt: str) -> int:
    return int(len(prompt) / _CHARS_PER_TOKEN) + 1


def fits(prompt: str, num_predict: int) -> bool:
    """Whether the prompt and its answer fit the context window."""
    return estimate_tokens(prompt) + num_predict + _CTX_MARGIN <= NUM_CTX


def truncated(prompt: str, seen: object) -> bool:
    """Whether Ollama cut the prompt before the model read it.

    A prompt that overflows the context is cut to about half of it and still
    answered with HTTP 200 (measured: 2875 tokens became 1026 at num_ctx
    2048). Only a prompt long enough to overflow can be affected.
    """
    return isinstance(seen, int) and len(prompt) > NUM_CTX * 2.2 and seen <= NUM_CTX // 2 + 64


def describe_error(exc: Exception) -> str:
    """A short reason a person can act on."""
    if isinstance(exc, httpx.ConnectError):
        return f"Ollama is not reachable at {config.OLLAMA_URL}"
    if isinstance(exc, httpx.TimeoutException):
        return "the model did not answer in time"
    if isinstance(exc, httpx.HTTPStatusError):
        body = ""
        try:
            body = exc.response.json().get("error") or ""
        except Exception:  # noqa: BLE001 - any body will do for an error message
            body = exc.response.text[:200]
        return f"Ollama answered HTTP {exc.response.status_code}" + (f": {body}" if body else "")
    if isinstance(exc, httpx.HTTPError):
        return f"Ollama could not be reached ({exc.__class__.__name__})"
    return str(exc) or exc.__class__.__name__


async def generate(prompt: str, schema: dict, *, num_predict: int, timeout: float, what: str,
                   temperature: float = 0.2) -> dict:
    """One schema-constrained call; the parsed JSON object. Raises LLMError."""
    if not fits(prompt, num_predict):
        raise LLMError("the request is too long for the model", invalid=True)
    payload = {
        "model": config.OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "format": schema,
        # Qwen3 thinks out loud by default; on a CPU that is minutes per call.
        "think": False,
        "options": {
            "num_thread": config.LLM_NUM_THREAD,
            "num_ctx": NUM_CTX,
            "num_predict": num_predict,
            "temperature": temperature,
        },
    }
    url = f"{config.OLLAMA_URL}/api/generate"
    started = time.monotonic()
    async with _lock:
        try:
            limits = httpx.Timeout(min(timeout, config.LLM_TIMEOUT), connect=10)
            async with httpx.AsyncClient(timeout=limits) as client:
                r = await client.post(url, json=payload)
                if r.status_code == 400:
                    body = r.text[:300]
                    logger.warning("Ollama refused the %s request: %s", what, body)
                    # Only a model without a reasoning mode is worth a second try;
                    # a schema it cannot convert fails the same way again.
                    if "think" in body.lower():
                        payload.pop("think", None)
                        r = await client.post(url, json=payload)
                r.raise_for_status()
                result = r.json()
        except httpx.HTTPError as exc:
            raise LLMError(describe_error(exc)) from exc
        except ValueError as exc:
            raise LLMError("Ollama sent an answer that could not be read", invalid=True) from exc

    if not isinstance(result, dict):
        raise LLMError("Ollama sent an answer that could not be read", invalid=True)
    if result.get("error"):
        raise LLMError(f"Ollama reported: {str(result['error'])[:200]}")
    seen = result.get("prompt_eval_count")
    logger.info("model %s: %.1f s, prompt %s tokens, answer %s tokens, %s", what, time.monotonic() - started,
                seen, result.get("eval_count"), result.get("done_reason"))
    if result.get("done_reason") not in (None, "stop"):
        raise LLMError("the model's answer was cut off", invalid=True)
    if truncated(prompt, seen):
        raise LLMError("the model did not read the whole request", invalid=True)
    raw = (result.get("response") or "").strip()
    try:
        obj = json.loads(raw)
    except ValueError as exc:
        raise LLMError("the model did not return valid JSON", invalid=True) from exc
    if not isinstance(obj, dict):
        raise LLMError("the model did not return a JSON object", invalid=True)
    return obj


# ── Reading the note ─────────────────────────────────────────────────────────

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "exclude": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 30}},
        "counts": {"type": "array", "maxItems": 6, "items": {
            "type": "object",
            "properties": {"what": {"type": "string", "maxLength": 30},
                           "min": {"type": "integer", "minimum": 0, "maximum": 7},
                           "max": {"type": "integer", "minimum": 0, "maximum": 7}},
            "required": ["what", "min", "max"]}},
        "day_wishes": {"type": "array", "maxItems": 7, "items": {
            "type": "object",
            "properties": {"weekday": {"type": "string", "enum": WEEKDAYS},
                           "wish": {"type": "string", "maxLength": 60},
                           "max_minutes": {"type": "integer", "minimum": 0, "maximum": 240}},
            "required": ["weekday", "wish", "max_minutes"]}},
        "max_minutes_weekdays": {"type": "integer", "minimum": 0, "maximum": 240},
        "max_minutes_weekend": {"type": "integer", "minimum": 0, "maximum": 240},
        "likes": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 30}},
    },
    "required": ["exclude", "counts", "day_wishes", "max_minutes_weekdays", "max_minutes_weekend", "likes"],
}

# The household's allergies and meats are deliberately not in this prompt:
# they leaked into the answer as wishes when they were.
NOTE_PROMPT = """You turn a household's note about next week's dinners into structured preferences. You do not choose meals. Use ONLY what the note says; when the note says nothing about a field, leave it empty or 0. The note may be in Dutch or English; always answer in English.

Fields:
- "exclude": every ingredient or kind of food the note says they do NOT want or do not like. Always the English word, singular, lower case. Examples: "no mushrooms please" -> ["mushroom"]; "geen koriander en geen spruitjes" -> ["coriander", "brussels sprout"].
- "counts": every wish about how OFTEN something should appear in the week. "what" is the thing (lower case), "min" and "max" are the number of dinners. Examples: "one soup this week" -> {{"what": "soup", "min": 1, "max": 1}}; "at least two vegetarian days" -> {{"what": "vegetarian", "min": 2, "max": 7}}; "pasta at most once" -> {{"what": "pasta", "min": 0, "max": 1}}; "use the slow cooker once" -> {{"what": "slow cooker", "min": 1, "max": 7}}; "een keer rijst graag" -> {{"what": "rice", "min": 1, "max": 1}}.
- "day_wishes": one entry for each weekday that the note names explicitly, and no entry for any other day ([] if the note names no weekday). "wish" is what they want that day in 1-4 words (e.g. "italian", "fish", "something special"), or "" if the note only gives a time limit for that day. "max_minutes" is a cooking-time limit given for that one day, otherwise 0.
- "max_minutes_weekdays": a cooking-time limit that the note gives for weekdays in general (all of Monday-Friday), otherwise 0. A limit for one or two named days belongs in "day_wishes" only, not here.
- "max_minutes_weekend": the same for Saturday and Sunday, otherwise 0.
- "likes": other things they like or ask for in general, with no count and no weekday (e.g. "wraps", "cheap", "hearty"). Lower case, short.

NOTE FROM THE HOUSEHOLD
\"\"\"{note}\"\"\"

Return the JSON object."""


async def parse_note(note: str) -> dict:
    """The note as the raw preference object; ``menu.understand`` cleans it up."""
    text = " ".join(note.replace('"""', '"').split())[:config.NOTES_MAX] or "(empty)"
    return await generate(NOTE_PROMPT.format(note=text), NOTE_SCHEMA, num_predict=400,
                          timeout=_TIMEOUT_NOTE, what="note")


# ── Choosing ─────────────────────────────────────────────────────────────────

def week_tokens(days: int) -> int:
    """The answer budget of a whole-week pick: about 8 tokens per day."""
    return 30 * days + 60


async def pick_week(prompt: str, schema: dict, days: int) -> dict:
    """One candidate number per weekday key; ``menu`` builds prompt and schema."""
    return await generate(prompt, schema, num_predict=week_tokens(days), timeout=_TIMEOUT_WEEK, what="week")


async def pick_day(prompt: str, schema: dict) -> dict:
    """``{"recipe_id": n}`` for one day (a repair or a swap)."""
    return await generate(prompt, schema, num_predict=30, timeout=_TIMEOUT_DAY, what="day")


# ── Dutch terms for unknown ingredients ──────────────────────────────────────

TERMS_PROMPT = """You help a Dutch household shop at Albert Heijn and Jumbo. Translate each recipe ingredient into the Dutch search term for the supermarket website.

For every numbered line return:
- "nl": the Dutch product name a shopper would type in the search box: 1 to 3 words, lower case, no quantity, no unit, no preparation words (chopped, sliced, diced, fresh, large), no brand. Use the normal Dutch supermarket word, not a literal translation.
- "pantry": true only for basic staples a kitchen already has: salt, pepper, water, cooking oil, flour, sugar, vinegar, stock cubes, common dried herbs and ground spices. Everything else (meat, fish, vegetables, fruit, dairy, pasta, rice, tins, sauces, fresh herbs, wine) is false.

Examples:
"sunflower oil" -> nl "zonnebloemolie", pantry true
"chicken thighs" -> nl "kippendijen", pantry false
"leek" -> nl "prei", pantry false
"kidney beans" -> nl "kidneybonen", pantry false
"fish sauce" -> nl "vissaus", pantry false
"dried oregano" -> nl "oregano", pantry true

LINES
{lines}

Return JSON: {{"items": [{{"i": <line number>, "nl": "...", "pantry": true/false}}]}} with one item per line, in order."""


def _terms_schema(n: int) -> dict:
    item = [{"type": "object",
             "properties": {"i": {"const": k}, "nl": {"type": "string", "maxLength": 40}, "pantry": {"type": "boolean"}},
             "required": ["i", "nl", "pantry"]} for k in range(1, n + 1)]
    return {"type": "object",
            "properties": {"items": {"type": "array", "minItems": n, "maxItems": n, "prefixItems": item}},
            "required": ["items"]}


async def suggest_terms(names: list[str]) -> list[dict]:
    """``{"nl": ..., "pantry": ...}`` per name, in order. Treat as suggestions:
    the model invents Dutch words about a third of the time."""
    if not names:
        return []
    lines = "\n".join(f'{i}. "{" ".join(name.split())[:60]}"' for i, name in enumerate(names, 1))
    obj = await generate(TERMS_PROMPT.format(lines=lines), _terms_schema(len(names)),
                         num_predict=40 * len(names) + 60, timeout=_TIMEOUT_TERMS, what="terms")
    items = obj.get("items")
    if not isinstance(items, list) or len(items) != len(names) or not all(isinstance(i, dict) for i in items):
        raise LLMError("the model did not answer every ingredient", invalid=True)
    return [{"nl": str(i.get("nl") or ""), "pantry": bool(i.get("pantry"))} for i in items]
