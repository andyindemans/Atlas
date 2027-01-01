"""Environment-driven settings, read once at import time."""
from __future__ import annotations

import os
import re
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


def _stores(name: str, default: str) -> tuple[str, ...]:
    """One to four Checkjebon store ids, in the order given, without repeats."""
    found: list[str] = []
    for word in (os.environ.get(name) or default).lower().split():
        if re.fullmatch(r"[a-z0-9_-]{1,20}", word) and word not in found:
            found.append(word)
    return tuple(found[:4]) or tuple(default.split())


def zone():
    try:
        return ZoneInfo(os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


# PostgreSQL. The database and the login role are both named after the
# service by default (see compose/compose-core.yaml).
DB_HOST = (os.environ.get("COOKBOOK_DB_HOST") or "postgres").strip()
DB_PORT = _int("COOKBOOK_DB_PORT", 5432, 1, 65535)
DB_NAME = (os.environ.get("COOKBOOK_DB_NAME") or "cookbook").strip()
DB_USER = (os.environ.get("COOKBOOK_DB_USER") or "cookbook").strip()
DB_PASSWORD = os.environ.get("COOKBOOK_DB_PASSWORD", "")
# Only the test suite sets this (a throwaway SQLite file); compose never does.
DB_URL = (os.environ.get("COOKBOOK_DB_URL") or "").strip()

OLLAMA_URL = _url("OLLAMA_URL", "http://ollama:11434")
OLLAMA_MODEL = (os.environ.get("OLLAMA_MODEL") or "qwen3.5:4b").strip()
LLM_NUM_THREAD = _int("LLM_NUM_THREAD", 4, 1, 128)
# The cap for one model call; each kind of call has a lower default of its own.
LLM_TIMEOUT = _int("COOKBOOK_LLM_TIMEOUT", 300, 10, 3600)

# The supermarkets the shopping list is priced at (ids of the price dataset).
STORES = _stores("COOKBOOK_STORES", "ah jumbo")

RECIPES_REFRESH_DAYS = _int("COOKBOOK_RECIPES_REFRESH_DAYS", 7, 1, 90)
PRICES_REFRESH_HOURS = _int("COOKBOOK_PRICES_REFRESH_HOURS", 6, 1, 168)

# Empty means the source's own default (see themealdb.py and pricefeed.py).
RECIPES_URL = _url("COOKBOOK_RECIPES_URL", "")
PRICES_URL = _url("COOKBOOK_PRICES_URL", "")

# The limits the page and the API share.
PEOPLE_MIN, PEOPLE_MAX = 1, 12
BUDGET_MIN, BUDGET_MAX = 10, 1000
NOTES_MAX = 600
