"""Environment-driven settings, read once at import time."""
from __future__ import annotations

import os
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _int(name: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        v = int(os.environ.get(name, "") or default)
    except ValueError:
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _url(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip().rstrip("/")


def zone():
    try:
        return ZoneInfo(os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


# PostgreSQL. The database and the login role are both named after the
# service by default (see compose/compose-core.yaml).
DB_HOST = (os.environ.get("OVERVIEW_DB_HOST") or "postgres").strip()
DB_PORT = _int("OVERVIEW_DB_PORT", 5432, 1, 65535)
DB_NAME = (os.environ.get("OVERVIEW_DB_NAME") or "overview").strip()
DB_USER = (os.environ.get("OVERVIEW_DB_USER") or "overview").strip()
DB_PASSWORD = os.environ.get("OVERVIEW_DB_PASSWORD", "")

CALENDAR_API_URL = _url("CALENDAR_API_URL", "http://calendar:8080")
TASKS_API_URL = _url("TASKS_API_URL", "http://tasks:8080")
SOURCE_TIMEOUT = _int("OVERVIEW_SOURCE_TIMEOUT", 10, 1, 120)

# Calendar whose events count as deadlines (the paperless enrichment writes
# payment deadlines there). Matched by name, case-insensitively.
DEADLINES_CALENDAR = (os.environ.get("CALENDAR_NAME") or "Deadlines").strip()

# How far ahead the "coming up" and "deadlines" lists look.
UPCOMING_DAYS = _int("OVERVIEW_UPCOMING_DAYS", 7, 1, 31)
DEADLINE_DAYS = _int("OVERVIEW_DEADLINE_DAYS", 30, 1, 365)

OLLAMA_URL = _url("OLLAMA_URL", "http://ollama:11434")
OLLAMA_MODEL = (os.environ.get("OLLAMA_MODEL") or "qwen3.5:4b").strip()
LLM_NUM_THREAD = _int("LLM_NUM_THREAD", 4, 1, 128)
LLM_TIMEOUT = _int("OVERVIEW_LLM_TIMEOUT", 600, 10, 3600)

SEED_HOUR = _int("OVERVIEW_SEED_HOUR", 3, 0, 23)

CALENDAR_PUBLIC_PATH = (os.environ.get("CALENDAR_PUBLIC_PATH") or "/calendar/").strip() or "/calendar/"
TASKS_PUBLIC_PATH = (os.environ.get("TASKS_PUBLIC_PATH") or "/tasks/").strip() or "/tasks/"
