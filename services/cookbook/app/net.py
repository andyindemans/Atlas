"""Guarded outbound fetch: every request the cookbook sends to the internet.

The upstream hosts are fixed (the recipe catalogue, the price dataset), so the
guard is an allow-list rather than the calendar's "anything public" check:
https only, every hop on the list, redirects followed by hand, the body
streamed against a hard size cap. Text a person typed never becomes part of a
URL path; it travels in ``params`` only.

Every failure surfaces as FetchError with a sentence the page can show.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "Atlas-Cookbook/0.1"
MAX_REDIRECTS = 3

# Production code never changes this; the tests swap it to reach a local
# plain-http server.
_SCHEMES: tuple[str, ...] = ("https",)

# How error sentences name an upstream; any other host is named by its hostname.
_SOURCE_NAMES = {
    "www.themealdb.com": "TheMealDB",
    "raw.githubusercontent.com": "GitHub",
}

_RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


class FetchError(Exception):
    """An upstream could not be fetched; the message is a short human sentence.

    ``status`` is the HTTP status when the upstream answered with an error
    (0 otherwise), ``retryable`` says whether trying again later can help, and
    ``retry_after`` carries the upstream's Retry-After in seconds (0 if none).
    """

    def __init__(self, message: str, *, status: int = 0, retryable: bool = False, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after


class NotModified(Exception):
    """The server answered 304: the copy matching the given ETag is still current."""


@dataclass(frozen=True)
class Fetched:
    """A fetched body with the validators needed to ask again cheaply."""

    body: bytes
    etag: str
    content_type: str
    url: str


# ── Checks ───────────────────────────────────────────────────────────────────

def _source_name(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    return _SOURCE_NAMES.get(host, host or "The server")


def _check_hop(url: str, allowed_hosts: frozenset[str]) -> None:
    """Refuse a URL that is not https on an allowed host; runs for every hop."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        has_credentials = bool(parts.username or parts.password)
    except ValueError:
        raise FetchError("That address is not valid.") from None
    if parts.scheme.lower() not in _SCHEMES:
        logger.warning("fetch refused, scheme %r: %s", parts.scheme, host)
        raise FetchError(f"Refusing to fetch over '{parts.scheme}': only https is allowed.")
    if has_credentials:
        raise FetchError("Refusing to fetch an address that carries a login.")
    if host not in allowed_hosts:
        logger.warning("fetch refused, host not on the list: %s", host)
        raise FetchError(f"Refusing to fetch from '{host}': it is not one of the cookbook's sources.")


def _size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f}".rstrip("0").rstrip(".") + " MB"
    return f"{max(1, n // 1024)} KB"


def _retry_after(resp: httpx.Response) -> float:
    try:
        return max(0.0, float(resp.headers.get("retry-after", "")))
    except ValueError:
        return 0.0


def _accept_header(accept: tuple[str, ...]) -> str:
    return ", ".join(a + "*" if a.endswith("/") else a for a in accept)


# ── Fetching ─────────────────────────────────────────────────────────────────

async def fetch(
    url: str,
    *,
    allowed_hosts: frozenset[str],
    params: dict | None = None,
    headers: dict | None = None,
    etag: str = "",
    max_bytes: int,
    timeout: float = 20.0,
    accept: tuple[str, ...] = (),
) -> Fetched:
    """GET ``url`` and return its body, refusing anything off the allow-list.

    ``allowed_hosts`` holds lower-case host names; the first URL and the target
    of every redirect (at most MAX_REDIRECTS) must be https on one of them.
    ``params`` is the only place for text that came from a person; it is sent
    with the first request and never with a redirect. ``etag`` makes the
    request conditional: a 304 raises NotModified. ``max_bytes`` caps the
    decoded body; a larger declared Content-Length is refused before reading.
    ``accept`` lists content-type prefixes ("application/json", "image/") of
    which the answer must match one. ``timeout`` bounds each phase (connect,
    each read), not the whole download.

    Raises FetchError for every other outcome.
    """
    name = _source_name(url)
    send = dict(headers or {})
    send["User-Agent"] = USER_AGENT
    if accept and not any(k.lower() == "accept" for k in send):
        send["Accept"] = _accept_header(accept)
    if etag:
        send["If-None-Match"] = etag

    current, query = url, params
    try:
        limits = httpx.Timeout(timeout, connect=min(timeout, 10.0))
        async with httpx.AsyncClient(timeout=limits, follow_redirects=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                _check_hop(current, allowed_hosts)
                name = _source_name(current)
                async with client.stream("GET", current, headers=send, params=query) as resp:
                    if resp.status_code == 304:
                        raise NotModified
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise FetchError(f"{name} sent a redirect without a target.")
                        current, query = str(resp.url.join(location)), None
                        continue
                    if not 200 <= resp.status_code < 300:
                        raise FetchError(
                            f"{name} answered HTTP {resp.status_code}.",
                            status=resp.status_code,
                            retryable=resp.status_code in _RETRYABLE_STATUS,
                            retry_after=_retry_after(resp),
                        )
                    content_type = (resp.headers.get("content-type") or "").strip()
                    if accept and not content_type.lower().startswith(tuple(a.lower() for a in accept)):
                        got = content_type.split(";")[0] or "an unlabelled file"
                        raise FetchError(f"{name} sent {got} where {' or '.join(accept)} was expected.")
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > max_bytes:
                        raise FetchError(f"{name} sent more than {_size(max_bytes)}.")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise FetchError(f"{name} sent more than {_size(max_bytes)}.")
                        chunks.append(chunk)
                    return Fetched(
                        body=b"".join(chunks),
                        etag=(resp.headers.get("etag") or "").strip(),
                        content_type=content_type,
                        url=str(resp.url),
                    )
        raise FetchError(f"{name} redirected too many times.")
    except httpx.TimeoutException:
        raise FetchError(f"{name} did not respond in time.", retryable=True) from None
    except httpx.InvalidURL:
        raise FetchError("That address is not valid.") from None
    except httpx.HTTPError as exc:
        logger.info("fetch failed: %s: %s", name, exc.__class__.__name__)
        raise FetchError(f"{name} could not be reached.", retryable=True) from None
