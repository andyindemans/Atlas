"""Write the day's briefing with the local Ollama model.

The model is asked for one JSON object (enforced by Ollama's ``format``), so
the page never has to parse prose. The prompt lists only what the calendar
and tasks services returned and tells the model not to add to it.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime

import httpx

from . import config

logger = logging.getLogger(__name__)

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "week_ahead": {"type": "string"},
        "quote": {"type": "string"},
        "quote_author": {"type": "string"},
    },
    "required": ["title", "summary", "week_ahead", "quote", "quote_author"],
}

PROMPT = """You write the short daily briefing shown on a household's home dashboard.

Today is {weekday} {date_long}.

TODAY'S CALENDAR
{today_events}

COMING DAYS
{upcoming_events}

TASKS DUE NOW
{open_tasks}

UPCOMING DEADLINES
{deadlines}

Write a JSON object with these fields:
- "title": a headline for today in 2 to 6 words. Warm, specific to the day, no punctuation at the end.
- "summary": Write a short daily household summary in 2–3 natural, plain-English sentences. Summarize what is happening today using the calendar events and task list above. Mention relevant events and tasks by name, including their times when available. When a task is assigned to a specific household member, mention their name naturally, without implying that one person is responsible for or should manage the other person's tasks. The summary is for the whole household, so do not address the reader as "you", "your", or "your tasks". Keep the tone relaxed, neutral, and practical. Do not make assumptions about who should do something, who has free time, or what someone ought to focus on. If both today's calendar and task list are empty, simply say that the household has a quiet or clear day ahead.
- "week_ahead": 1 or 2 sentences about the coming days and upcoming deadlines listed above. If nothing is listed, say the days ahead look open.
- "quote": one short real quote (under 25 words) from a well-known writer, thinker or public figure that suits the mood of this day.
- "quote_author": the name of the person the quote is from.

Rules: use only the items listed above and never invent events, tasks, people or dates. Plain text only: no markdown, no lists, no emojis. Do not repeat the date in the summary. Keep the whole thing under 140 words."""

_NOTHING = "(nothing)"


def _fmt_time(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%H:%M")


def _fmt_day(iso_date: str) -> str:
    d = date.fromisoformat(iso_date)
    return d.strftime("%A %d %B").replace(" 0", " ")


def _event_line(e: dict, with_day: bool = False) -> str:
    when = "all day" if e["all_day"] else f"{_fmt_time(e['start'])}-{_fmt_time(e['end'])}"
    if with_day:
        when = f"{_fmt_day(e['date'])}, {when}"
    bits = [f"- {when}: {e['summary']}"]
    if e.get("location"):
        bits.append(f"at {e['location']}")
    if e.get("calendar"):
        bits.append(f"[{e['calendar']}]")
    return " ".join(bits)


def _task_line(t: dict, with_due: bool = False) -> str:
    s = f"- {t['title']}"
    if t.get("assignee"):
        s += f" ({t['assignee']})"
    if with_due and t.get("due_date"):
        s += f", due {_fmt_day(t['due_date'])}"
    elif t.get("due_date") and t.get("days_until") is not None and t["days_until"] < 0:
        s += f", {-t['days_until']} day(s) overdue"
    return s


def build_prompt(data: dict, limits: tuple[int, int, int, int] = (12, 20, 15, 12)) -> str:
    """Render the fetched data into the prompt, capped so it fits the context."""
    n_today, n_up, n_tasks, n_dead = limits
    today = date.fromisoformat(data["today"])

    def block(lines: list[str], total: int, cap: int) -> str:
        if not lines:
            return _NOTHING
        if total > cap:
            lines = lines + [f"- and {total - cap} more"]
        return "\n".join(lines)

    ev_today = data.get("events_today") or []
    ev_up = data.get("events_upcoming") or []
    open_tasks = data.get("open_tasks") or []
    dl = [_event_line(e, with_day=True) for e in (data.get("deadlines") or [])]
    dl += [_task_line(t, with_due=True) for t in (data.get("upcoming_tasks") or [])]

    return PROMPT.format(
        weekday=today.strftime("%A"),
        date_long=today.strftime("%d %B %Y").lstrip("0"),
        today_events=block([_event_line(e) for e in ev_today[:n_today]], len(ev_today), n_today),
        upcoming_events=block([_event_line(e, with_day=True) for e in ev_up[:n_up]], len(ev_up), n_up),
        open_tasks=block([_task_line(t) for t in open_tasks[:n_tasks]], len(open_tasks), n_tasks),
        deadlines=block(dl[:n_dead], len(dl), n_dead),
    )


def _clean(s: object, limit: int) -> str:
    text = " ".join(str(s or "").split())
    return text[:limit].strip()


async def generate(data: dict) -> dict:
    """Ask the model for the briefing. Raises on any failure."""
    payload = {
        "model": config.OLLAMA_MODEL,
        "prompt": build_prompt(data),
        "stream": False,
        "format": SCHEMA,
        # Qwen3 is a hybrid reasoning model and thinks out loud by default;
        # on a CPU that is minutes of latency for a short piece of text.
        "think": False,
        "options": {
            "num_thread": config.LLM_NUM_THREAD,
            "num_ctx": 4096,
            "num_predict": 400,
            "temperature": 0.7,
        },
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(config.LLM_TIMEOUT, connect=10)) as client:
        url = f"{config.OLLAMA_URL}/api/generate"
        r = await client.post(url, json=payload)
        if r.status_code == 400:
            # Models without a reasoning mode reject the "think" option outright.
            logger.info("retrying without the 'think' option")
            payload.pop("think", None)
            r = await client.post(url, json=payload)
        r.raise_for_status()
        result = r.json()

    if result.get("error"):
        raise RuntimeError(f"ollama: {result['error']}")
    raw = (result.get("response") or "").strip()
    if not raw:
        raise RuntimeError("the model returned an empty response")
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"the model did not return valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise RuntimeError("the model did not return a JSON object")

    out = {
        "title": _clean(obj.get("title"), 80).rstrip(".!"),
        "summary": _clean(obj.get("summary"), 900),
        "week_ahead": _clean(obj.get("week_ahead"), 500),
        "quote": _clean(obj.get("quote"), 300).strip('"“”'),
        "quote_author": _clean(obj.get("quote_author"), 80).lstrip("-—– "),
    }
    if not out["summary"]:
        raise RuntimeError("the model returned no summary")
    return out


def describe_error(exc: Exception) -> str:
    """A one-line reason a person can act on."""
    if isinstance(exc, httpx.ConnectError):
        return f"Ollama is not reachable at {config.OLLAMA_URL}"
    if isinstance(exc, httpx.TimeoutException):
        return f"The model did not answer within {config.LLM_TIMEOUT} seconds"
    if isinstance(exc, httpx.HTTPStatusError):
        body = ""
        try:
            body = exc.response.json().get("error") or ""
        except Exception:  # noqa: BLE001
            body = exc.response.text[:200]
        return f"Ollama answered HTTP {exc.response.status_code}" + (f": {body}" if body else "")
    return str(exc) or exc.__class__.__name__
