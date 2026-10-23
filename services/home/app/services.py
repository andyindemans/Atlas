"""Registry of the services shown in the dashboard sidebar.

Order matters: it is the order of the sidebar, and the first entry is the
service opened by default. ``url`` is the public path the browser loads in the
viewport (all services share one domain behind Traefik, so same-origin framing
works). ``health_url`` is probed from inside the Docker network to drive the
status dots; leave it empty to skip probing for a service.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Service:
    slug: str
    name: str
    tagline: str
    url: str
    icon: str
    health_url: str = ""

    def public(self) -> dict:
        """The subset of fields that is safe to send to the browser."""
        d = asdict(self)
        d.pop("health_url")
        return d


SERVICES: tuple[Service, ...] = (
    Service(
        slug="overview",
        name="Overview",
        tagline="Today, at a glance",
        url="/overview/",
        icon="overview",
        health_url="http://overview:8080/api/health",
    ),
    Service(
        slug="planner",
        name="Planner",
        tagline="Your week, laid out",
        url="/planner/",
        icon="planner",
        health_url="http://planner:8080/api/health",
    ),
    Service(
        slug="calendar",
        name="Calendar",
        tagline="Your month, at a glance",
        url="/calendar/",
        icon="calendar",
        health_url="http://calendar:8080/api/health",
    ),
    Service(
        slug="tasks",
        name="Tasks",
        tagline="One thing at a time",
        url="/tasks/",
        icon="tasks",
        health_url="http://tasks:8080/api/health",
    ),
    Service(
        slug="paperless",
        name="Paperless",
        tagline="A tidy shelf of files",
        url="/paperless/",
        icon="documents",
        health_url="http://paperless-ngx:8000/accounts/login/",
    ),
    Service(
        slug="budgets",
        name="Budgets",
        tagline="Where every euro goes",
        url="/",
        icon="budgets",
        health_url="http://actual-budget:5006/health",
    ),
    Service(
        slug="search",
        name="Search",
        tagline="Quiet, private web results",
        url="/search/",
        icon="search",
        health_url="http://searxng:8080/healthz",
    ),
)


# ── Status probing ──

PROBE_TIMEOUT_S = 3.0
STATUS_TTL_S = 10.0

_status_cache: dict[str, dict] = {}
_status_cached_at = 0.0
_status_lock = asyncio.Lock()


async def _probe(client: httpx.AsyncClient, svc: Service) -> tuple[str, dict]:
    if not svc.health_url:
        return svc.slug, {"ok": None, "latency_ms": None}
    started = time.monotonic()
    try:
        r = await client.get(svc.health_url)
        ok = r.status_code < 500
    except httpx.HTTPError as exc:
        log.debug("probe %s failed: %s", svc.slug, exc)
        ok = False
    latency = round((time.monotonic() - started) * 1000)
    return svc.slug, {"ok": ok, "latency_ms": latency}


async def get_status(fresh: bool = False) -> dict[str, dict]:
    """Reachability of every service, cached for STATUS_TTL_S seconds.

    ``fresh`` skips the cache: used by the "Retry" button in the UI.
    """
    global _status_cache, _status_cached_at
    async with _status_lock:
        if not fresh and _status_cache and time.monotonic() - _status_cached_at < STATUS_TTL_S:
            return _status_cache
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S, follow_redirects=True) as client:
            results = await asyncio.gather(*(_probe(client, s) for s in SERVICES))
        _status_cache = dict(results)
        _status_cached_at = time.monotonic()
        return _status_cache
