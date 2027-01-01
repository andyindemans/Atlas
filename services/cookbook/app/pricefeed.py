"""Keeping the price list fresh: download, validate, store, swap.

The Checkjebon file changes about once a day. ``PriceFeed`` owns the live
``PriceIndex``. At start-up it rebuilds the index from the copy the service
stored last time, so prices are there at once; from then on it asks the source
every few hours with a conditional request, which costs nothing when the file
is unchanged.

A new file replaces the old one only after ``PriceIndex.from_bytes`` accepted
it. A broken upstream (HTML instead of JSON, a store that shrank to fifty
products, a server that never answers) therefore costs an error message and
nothing else: the service keeps serving the copy it had.

The download goes through the service's guarded fetch (``net.fetch``): https
only, the configured host on every redirect hop, and a size cap.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

from .prices import DatasetError, PriceIndex

logger = logging.getLogger(__name__)

DATASET_URL = "https://raw.githubusercontent.com/supermarkt/checkjebon/main/data/supermarkets.json"
HOST = "raw.githubusercontent.com"

MAX_BYTES = 40 * 1024 * 1024       # decompressed; today's file is 10 MB
DEADLINE = 120.0                   # seconds for one whole download
FETCH_TIMEOUT = 30.0               # seconds the server may stay silent
ACCEPT = ("text/plain", "application/json")  # GitHub serves the raw file as text/plain
RETRY_SECONDS = 30 * 60            # wait after a failed refresh
STALE_SECONDS = 3 * 86400          # no successful check for this long: the page warns
MIN_REFRESH_HOURS = 5 / 60         # the source caches for five minutes; asking sooner is pointless
JITTER = 0.10                      # so that restarts do not line the checks up

# net.fetch(url, *, allowed_hosts, etag, max_bytes, timeout, accept) -> Fetched
Fetch = Callable[..., Awaitable[Any]]


@dataclass(slots=True)
class Meta:
    """What is known about the stored copy. Times are epoch seconds, 0 when unknown."""

    etag: str = ""
    sha256: str = ""
    size: int = 0
    fetched_at: float = 0.0        # when a new version was last stored
    checked_at: float = 0.0        # when the source last confirmed or replaced it


class Storage(Protocol):
    """Where the last good copy survives a restart. The methods block: they run in a thread."""

    def load(self) -> tuple[bytes, Meta] | None:
        """The stored payload and its meta, or None when nothing was stored yet."""

    def save(self, raw: bytes, meta: Meta) -> None:
        """Replace the stored payload and its meta."""

    def save_meta(self, meta: Meta) -> None:
        """Update the meta only; the payload is unchanged."""


def _iso(seconds: float) -> str:
    if seconds <= 0:
        return ""
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build(raw: bytes, stores: Sequence[str], expect_sha256: str = "") -> tuple[PriceIndex, str]:
    """Checksum and index a payload; blocks for about 1.5 s."""
    digest = hashlib.sha256(raw).hexdigest()
    if expect_sha256 and digest != expect_sha256:
        raise DatasetError("the payload does not match its checksum")
    return PriceIndex.from_bytes(raw, stores), digest


class PriceFeed:
    """The live price index and the loop that keeps it current.

    ``index`` is replaced by assignment and never changed in place, so a job
    that prices a whole shopping list should read ``feed.index`` once and keep
    using that object. ``fetch`` defaults to ``net.fetch``; the tests pass their
    own.
    """

    def __init__(self, storage: Storage, *, url: str = DATASET_URL, stores: Sequence[str] = ("ah", "jumbo"),
                 refresh_hours: float = 6.0, fetch: Fetch | None = None) -> None:
        self.storage = storage
        self.url = url
        self.stores = tuple(stores)
        self.refresh_hours = max(float(refresh_hours), MIN_REFRESH_HOURS)
        self.index: PriceIndex | None = None
        self.meta: Meta | None = None
        self.last_error = ""
        # An operator may point the url at a mirror: only that host is fetched from.
        host = (urlsplit(url).hostname or "").lower()
        self._hosts = frozenset({host}) if host else frozenset()
        self._fetch = fetch
        self._lock = asyncio.Lock()
        self._settled = False              # a first refresh has finished, whatever its result
        self._sleep = asyncio.sleep        # the tests replace the clock and the sleep
        self._clock = time.time

    # ── Start-up ─────────────────────────────────────────────────────────────

    async def load_stored(self) -> bool:
        """Build the index from the stored copy; False when there is none or it is unusable."""
        try:
            stored = await asyncio.to_thread(self.storage.load)
            if not stored:
                return False
            raw, meta = stored
            index, _digest = await asyncio.to_thread(_build, raw, self.stores, meta.sha256)
        except Exception as exc:  # noqa: BLE001 - a broken store must not stop the service
            self.last_error = f"The stored price list could not be used: {_reason(exc)}"
            logger.warning("stored price list unusable: %s", exc)
            return False
        self.index, self.meta = index, meta
        logger.info("price list loaded from the stored copy (%d bytes, fetched %s)", len(raw), _iso(meta.fetched_at))
        return True

    # ── One refresh ──────────────────────────────────────────────────────────

    async def refresh(self) -> str:
        """Ask the source for a newer file: "updated", "not-modified" or "failed".

        Never raises and never drops the current index. After "failed",
        ``last_error`` holds a sentence for the page.
        """
        async with self._lock:
            try:
                result = await self._refresh()
                self.last_error = ""
            except Exception as exc:  # noqa: BLE001 - whatever went wrong, the current index stays
                self.last_error = _reason(exc)
                logger.warning("price list refresh failed: %s", self.last_error)
                result = "failed"
            finally:
                self._settled = True
            return result

    async def _refresh(self) -> str:
        from . import net  # imported late so this module loads without the HTTP client

        fetch = self._fetch or net.fetch
        # Without a live index a 304 would leave the service with nothing.
        etag = self.meta.etag if self.index is not None and self.meta is not None else ""
        try:
            async with asyncio.timeout(DEADLINE):
                fetched = await fetch(self.url, allowed_hosts=self._hosts, etag=etag, max_bytes=MAX_BYTES,
                                      timeout=FETCH_TIMEOUT, accept=ACCEPT)
        except net.NotModified:
            if self.index is None or self.meta is None:
                raise DatasetError("the source says nothing changed, but there is no stored copy") from None
            await self._confirm(etag)
            return "not-modified"
        raw: bytes = fetched.body
        index, digest = await asyncio.to_thread(_build, raw, self.stores)
        new_etag = str(fetched.etag or "")[:200]
        if self.index is not None and self.meta is not None and digest == self.meta.sha256:
            # The server ignored the validator and sent the same bytes again.
            await self._confirm(new_etag)
            return "not-modified"
        # Serve the new prices even if storing them fails below: the meta then
        # stays as it was, so the next attempt downloads and stores again.
        self.index = index
        now = self._clock()
        meta = Meta(etag=new_etag, sha256=digest, size=len(raw), fetched_at=now, checked_at=now)
        await asyncio.to_thread(self.storage.save, raw, meta)
        self.meta = meta
        logger.info("price list updated: %d bytes, %s", len(raw),
                    ", ".join(f"{s.id} {s.products}" for s in index.stores.values()))
        return "updated"

    async def _confirm(self, etag: str) -> None:
        """The source confirmed the copy in use: remember when."""
        assert self.meta is not None
        self.meta = replace(self.meta, etag=etag or self.meta.etag, checked_at=self._clock())
        try:
            await asyncio.to_thread(self.storage.save_meta, self.meta)
        except Exception as exc:  # noqa: BLE001 - only the bookkeeping failed; the check itself succeeded
            logger.warning("price list check time could not be stored: %s", exc)

    # ── The loop ─────────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Load the stored copy, refresh at once, then keep checking. Cancel the task to stop it."""
        await self.load_stored()
        while True:
            result = await self.refresh()
            if result == "failed":
                pause = float(RETRY_SECONDS)
            else:
                pause = self.refresh_hours * 3600.0 * random.uniform(1.0 - JITTER, 1.0 + JITTER)
            await self._sleep(pause)

    # ── For the page ─────────────────────────────────────────────────────────

    def status(self) -> dict:
        """The feed's state as the API returns it."""
        index, meta = self.index, self.meta
        if index is not None:
            state = "ready"
        elif self._settled:
            state = "unavailable"
        else:
            state = "loading"
        stale = index is not None and meta is not None and self._clock() - meta.checked_at > STALE_SECONDS
        return {
            "status": state,
            "stores": [{"id": s.id, "name": s.name, "products": s.products} for s in index.stores.values()]
            if index is not None else [],
            "updated_at": _iso(meta.fetched_at) if meta is not None else "",
            "checked_at": _iso(meta.checked_at) if meta is not None else "",
            "stale": stale,
            "error": self.last_error,
        }


def _reason(exc: Exception) -> str:
    """A sentence for the page; a fetch failure already is one."""
    if isinstance(exc, DatasetError):
        return f"The price list was refused: {exc}."
    if isinstance(exc, TimeoutError):
        return f"The price list did not arrive within {DEADLINE:g} seconds."
    if type(exc).__name__ == "FetchError":
        return str(exc)
    return f"The price list could not be refreshed ({type(exc).__name__}: {exc})"[:300]
