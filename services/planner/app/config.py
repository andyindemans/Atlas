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


DB_PATH = os.environ.get("PLANNER_DB_PATH", "./data/planner.db")

CALENDAR_API_URL = _url("CALENDAR_API_URL", "http://calendar:8080")
TASKS_API_URL = _url("TASKS_API_URL", "http://tasks:8080")
SOURCE_TIMEOUT = _int("PLANNER_SOURCE_TIMEOUT", 10, 1, 120)

CALENDAR_PUBLIC_PATH = (os.environ.get("CALENDAR_PUBLIC_PATH") or "/calendar/").strip() or "/calendar/"
TASKS_PUBLIC_PATH = (os.environ.get("TASKS_PUBLIC_PATH") or "/tasks/").strip() or "/tasks/"
