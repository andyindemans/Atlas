"""Mirror client for TheMealDB, the keyless recipe source.

The catalogue is small (about 800 meals) and the API sends no cache headers,
so the service mirrors it into its own database on a schedule instead of
querying it per request. A full mirror costs about 53 requests:

1. ``search.php?f=<a-z, 0-9>`` returns the full meal objects whose name
   starts with that character.
2. ``categories.php`` + ``filter.php?c=<category>`` give the complete id list,
   which catches the few names that start with a space or a letter like "Æ".
3. ``lookup.php?i=<id>`` fetches only the ids step 1 missed.

TheMealDB must be credited as the source wherever its recipes are shown.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import string
import time

from . import net

logger = logging.getLogger(__name__)

HOST = "www.themealdb.com"
# "1" is the documented public test key.
BASE = "https://www.themealdb.com/api/json/v1/1"

MIN_MEALS = 300          # fewer than this cannot be the whole catalogue
MAX_BYTES = 4 * 1024 * 1024   # the largest answer (search.php?f=c) is about 0.3 MB
TIMEOUT = 30.0

_ALLOWED = frozenset({HOST})
_PAUSE = 0.25            # between calls: no rate limit is published, so stay polite
_ATTEMPTS = 4
_BACKOFF = 2.0           # seconds; doubles per failed attempt
_MAX_WAIT = 30.0
_MAX_LOOKUPS = 60        # a mirror that needs more single lookups than this is broken

_THUMB_RX = re.compile(r"https://www\.themealdb\.com/images/media/meals/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)")


# ── Requests ─────────────────────────────────────────────────────────────────

async def _get(path: str, **params: str) -> dict:
    """One API call as parsed JSON, retried with backoff while that can help."""
    for attempt in range(_ATTEMPTS):
        try:
            fetched = await net.fetch(
                f"{BASE}/{path}", allowed_hosts=_ALLOWED, params=params or None,
                max_bytes=MAX_BYTES, timeout=TIMEOUT, accept=("application/json",),
            )
        except net.FetchError as exc:
            if not exc.retryable or attempt == _ATTEMPTS - 1:
                raise
            wait = min(_MAX_WAIT, max(exc.retry_after, _BACKOFF * 2 ** attempt))
            logger.warning("TheMealDB %s failed (%s); retrying in %.0f s", path, exc, wait)
            await asyncio.sleep(wait)
            continue
        try:
            payload = json.loads(fetched.body)
        except ValueError:
            raise net.FetchError("TheMealDB sent an answer that could not be read.") from None
        if not isinstance(payload, dict):
            raise net.FetchError("TheMealDB sent an answer that could not be read.")
        await asyncio.sleep(_PAUSE)
        return payload
    raise net.FetchError("TheMealDB could not be reached.")


def _meal_list(payload: dict) -> list[dict]:
    """The meal objects of a response.

    ``meals`` comes in four shapes: a list, null (no match), a dict (the
    premium-only endpoints) or a string ("Invalid ID"). Only a list counts.
    """
    meals = payload.get("meals")
    if not isinstance(meals, list):
        return []
    return [m for m in meals if isinstance(m, dict) and str(m.get("idMeal") or "").strip()]


# ── Mirror ───────────────────────────────────────────────────────────────────

async def fetch_catalogue() -> list[dict]:
    """Every raw meal object of the catalogue, ordered by id.

    Takes about 20 seconds. Raises net.FetchError when a request keeps failing
    or the result is implausibly small, so the caller can keep its last copy.
    """
    started = time.monotonic()
    requests = 0
    meals: dict[str, dict] = {}
    for char in string.ascii_lowercase + string.digits:
        for meal in _meal_list(await _get("search.php", f=char)):
            meals[str(meal["idMeal"]).strip()] = meal
        requests += 1

    categories = (await _get("categories.php")).get("categories")
    requests += 1
    listed: set[str] = set()
    for category in categories if isinstance(categories, list) else []:
        name = category.get("strCategory") if isinstance(category, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        for stub in _meal_list(await _get("filter.php", c=name)):
            listed.add(str(stub["idMeal"]).strip())
        requests += 1

    missed = sorted(listed - meals.keys())
    if len(missed) > _MAX_LOOKUPS:
        raise net.FetchError(f"TheMealDB returned an incomplete catalogue ({len(missed)} recipes missing).")
    for meal_id in missed:
        found = _meal_list(await _get("lookup.php", i=meal_id))
        requests += 1
        if found:
            meals[meal_id] = found[0]

    if len(meals) < MIN_MEALS:
        raise net.FetchError(f"TheMealDB returned only {len(meals)} recipes, which cannot be the whole catalogue.")
    logger.info("TheMealDB mirror: %s meals, %s requests, %.1f s (%s looked up one by one)",
                len(meals), requests, time.monotonic() - started, len(missed))
    return [meals[key] for key in sorted(meals, key=lambda k: (len(k), k))]


# ── Images ───────────────────────────────────────────────────────────────────

def image_url(raw_meal: dict, size: str = "full") -> str | None:
    """The upstream URL of a meal's photo, or None when it is not a TheMealDB thumb.

    ``size`` is "full" (700x700) or "small" (150x150). Those are the only
    reliable variants: "/medium" and "/large" changed meaning for meals
    uploaded since 2026-04. The browser never loads this URL itself; the
    service fetches it through net.fetch and serves the bytes.
    """
    thumb = raw_meal.get("strMealThumb") if isinstance(raw_meal, dict) else None
    if not isinstance(thumb, str) or not _THUMB_RX.fullmatch(thumb.strip()):
        return None
    if size == "small":
        return thumb.strip() + "/small"
    if size == "full":
        return thumb.strip()
    return None
