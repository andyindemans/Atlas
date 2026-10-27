"""ICS (iCalendar) subscriptions: fetch a remote feed and mirror it locally.

A subscribed calendar is a read-only mirror. Every sync re-parses the feed and
replaces that calendar's events wholesale, so nothing is merged and no local
edit can survive -- which is why the router refuses writes to these calendars.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse, urlunparse

import httpx
from icalendar import Calendar as ICalendar
from sqlalchemy.orm import Session

from .database import CalendarCal, CalendarEvent

logger = logging.getLogger(__name__)

# ── Tunables (env-overridable) ───────────────────────────────────────────────

REFRESH_MINUTES = max(5, int(os.environ.get("CALENDAR_ICS_REFRESH_MINUTES", "60")))
FETCH_TIMEOUT = float(os.environ.get("CALENDAR_ICS_TIMEOUT", "20"))
MAX_BYTES = int(os.environ.get("CALENDAR_ICS_MAX_BYTES", str(8 * 1024 * 1024)))
MAX_EVENTS = 20000
# Feeds on the LAN / other compose services are refused unless this is set.
ALLOW_PRIVATE = os.environ.get("CALENDAR_ICS_ALLOW_PRIVATE", "").strip().lower() in {"1", "true", "yes"}

MAX_REDIRECTS = 5
USER_AGENT = "Atlas-Calendar/0.1 (+ics-subscription)"

# Fixed namespace so derived uids are stable across restarts and rebuilds.
_UID_NAMESPACE = uuid.UUID("1b2f7c46-6a1e-5f2b-9d2a-7c1f4b8e35d0")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class IcsError(Exception):
    """A subscription could not be fetched or parsed; message is user-facing."""


class NotModified(Exception):
    """The server answered 304 -- the cached mirror is still current."""


# ── URL validation ───────────────────────────────────────────────────────────

def normalize_url(raw: str) -> str:
    """Validate a subscription URL and return it in canonical http(s) form.

    ``webcal://`` is the conventional scheme for calendar feeds and is just
    https in disguise, so it is rewritten rather than rejected.
    """
    raw = (raw or "").strip()
    if not raw:
        raise IcsError("Enter a calendar URL.")
    if len(raw) > 2000:
        raise IcsError("That URL is too long.")

    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme in {"webcal", "webcals"}:
        scheme = "https"
    elif not scheme:
        # Bare "example.com/feed.ics" -- assume https rather than failing.
        parsed = urlparse(f"https://{raw}")
        scheme = "https"
    if scheme not in {"http", "https"}:
        raise IcsError(f"Unsupported URL scheme '{parsed.scheme}'. Use http, https or webcal.")
    if not parsed.hostname:
        raise IcsError("That URL has no host.")
    return urlunparse((scheme, parsed.netloc, parsed.path, parsed.params, parsed.query, ""))


def _assert_public_host(url: str) -> None:
    """Refuse feeds that resolve to private/loopback space.

    The service shares a Docker network with the other Atlas containers, so an
    unchecked URL is a request forgery primitive against them. Homelab users
    with a genuinely local feed can opt out via CALENDAR_ICS_ALLOW_PRIVATE.
    """
    if ALLOW_PRIVATE:
        return
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise IcsError(f"Could not resolve '{host}'.")
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise IcsError(
                f"'{host}' resolves to a private address. "
                "Set CALENDAR_ICS_ALLOW_PRIVATE=true to allow local feeds."
            )


# ── Fetching ─────────────────────────────────────────────────────────────────

def fetch_ics(url: str, etag: str | None = None, last_modified: str | None = None) -> tuple[str, str | None, str | None]:
    """GET an ICS feed, following redirects by hand so every hop is re-checked.

    Returns ``(text, etag, last_modified)``. Raises :class:`NotModified` when
    the server confirms the cached copy is still current.
    """
    headers = {"User-Agent": USER_AGENT, "Accept": "text/calendar, text/plain;q=0.9, */*;q=0.5"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    current = url
    try:
        with httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                _assert_public_host(current)
                with client.stream("GET", current, headers=headers) as resp:
                    if resp.status_code == 304:
                        raise NotModified
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise IcsError("The server sent a redirect without a target.")
                        current = normalize_url(str(resp.url.join(location)))
                        continue
                    if resp.status_code == 401 or resp.status_code == 403:
                        raise IcsError("That calendar needs authentication; use a private/secret ICS link.")
                    if resp.status_code == 404:
                        raise IcsError("The feed was not found (404). Check the URL.")
                    if resp.status_code >= 400:
                        raise IcsError(f"The server answered HTTP {resp.status_code}.")

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise IcsError(f"That feed is larger than {MAX_BYTES // (1024 * 1024)} MB.")
                        chunks.append(chunk)
                    text = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
                    # NUL means nothing in iCalendar, and PostgreSQL refuses to
                    # store it in text, so a stray one would fail the whole sync.
                    text = text.replace("\x00", "")
                    return text, resp.headers.get("etag"), resp.headers.get("last-modified")
        raise IcsError("Too many redirects.")
    except httpx.TimeoutException:
        raise IcsError("The calendar server did not respond in time.")
    except httpx.HTTPError as e:
        raise IcsError(f"Could not reach the calendar server: {e.__class__.__name__}")


# ── Parsing ──────────────────────────────────────────────────────────────────

def _to_naive(value) -> tuple[datetime, bool]:
    """Normalise an ICS date/datetime to ``(naive datetime, is_utc)``.

    Mirrors ``recurrence.parse_dt_pair``: tz-aware values become naive UTC and
    are flagged; floating values are kept as wall-clock.
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None), True
        return value, False
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day), False
    raise IcsError("Unsupported date value in feed.")


def _is_all_day(value) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _occurrence_key(dt: datetime, all_day: bool) -> str:
    """Format an occurrence the way ``recurrence.expand_rrule`` keys exdates."""
    return dt.strftime("%Y-%m-%d") if all_day else dt.strftime("%Y-%m-%dT%H:%M")


def _text(component, name: str) -> str:
    value = component.get(name)
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:
        return ""


def _exdate_values(component) -> list:
    """Flatten EXDATE, which may repeat and may hold several dates each."""
    raw = component.get("EXDATE")
    if raw is None:
        return []
    groups = raw if isinstance(raw, list) else [raw]
    out = []
    for group in groups:
        for item in getattr(group, "dts", []):
            out.append(item.dt)
    return out


def _event_uid(calendar_id: str, ics_uid: str, recurrence_key: str = "") -> str:
    return str(uuid.uuid5(_UID_NAMESPACE, f"{calendar_id}\x00{ics_uid}\x00{recurrence_key}"))


def parse_ics(text: str, calendar_id: str) -> tuple[list[dict], str]:
    """Parse a feed into event dicts ready for the DB, plus its display name."""
    try:
        cal = ICalendar.from_ical(text)
    except Exception as e:
        raise IcsError(f"That does not look like a valid ICS feed ({e.__class__.__name__}).")

    feed_name = ""
    for key in ("X-WR-CALNAME", "NAME"):
        value = cal.get(key)
        if value:
            feed_name = str(value).strip()
            break

    bases: dict[str, dict] = {}     # ICS UID -> event dict for the master event
    overrides: list[dict] = []
    extra_exdates: dict[str, set[str]] = {}
    skipped = 0

    for comp in cal.walk("VEVENT"):
        if len(bases) + len(overrides) >= MAX_EVENTS:
            logger.warning("ICS feed for %s exceeded %d events; truncating", calendar_id, MAX_EVENTS)
            break
        if _text(comp, "STATUS").upper() == "CANCELLED":
            continue

        dtstart_prop = comp.get("DTSTART")
        if dtstart_prop is None:
            skipped += 1
            continue
        try:
            all_day = _is_all_day(dtstart_prop.dt)
            dtstart, start_utc = _to_naive(dtstart_prop.dt)
        except Exception:
            skipped += 1
            continue

        is_utc = start_utc and not all_day
        dtend_prop = comp.get("DTEND")
        duration_prop = comp.get("DURATION")
        if dtend_prop is not None:
            try:
                dtend, end_utc = _to_naive(dtend_prop.dt)
                is_utc = is_utc or (end_utc and not all_day)
            except Exception:
                dtend = dtstart + (timedelta(days=1) if all_day else timedelta(hours=1))
        elif duration_prop is not None and isinstance(getattr(duration_prop, "dt", None), timedelta):
            dtend = dtstart + duration_prop.dt
        else:
            # RFC 5545 gives a bare DATE one day and a bare DATE-TIME zero
            # length; a zero-length event has nothing to draw, so match the
            # app's own one-hour default instead.
            dtend = dtstart + (timedelta(days=1) if all_day else timedelta(hours=1))
        if dtend <= dtstart:
            dtend = dtstart + (timedelta(days=1) if all_day else timedelta(hours=1))

        ics_uid = _text(comp, "UID") or _event_uid(calendar_id, f"{dtstart.isoformat()}|{_text(comp, 'SUMMARY')}")

        rrule_prop = comp.get("RRULE")
        rrule = ""
        if rrule_prop is not None:
            try:
                rrule = rrule_prop.to_ical().decode("utf-8", errors="replace")
            except Exception:
                rrule = ""

        exdates: set[str] = set()
        for value in _exdate_values(comp):
            try:
                ex_dt, _ = _to_naive(value)
            except Exception:
                continue
            exdates.add(_occurrence_key(ex_dt, all_day))

        record = {
            "calendar_id": calendar_id,
            "summary": _text(comp, "SUMMARY") or "(no title)",
            "description": _text(comp, "DESCRIPTION"),
            "location": _text(comp, "LOCATION"),
            "dtstart": dtstart,
            "dtend": dtend,
            "all_day": all_day,
            "is_utc": is_utc,
            "rrule": rrule,
            "exdates": exdates,
        }

        recurrence_id = comp.get("RECURRENCE-ID")
        if recurrence_id is not None:
            try:
                occ_dt, _ = _to_naive(recurrence_id.dt)
            except Exception:
                skipped += 1
                continue
            key = _occurrence_key(occ_dt, _is_all_day(recurrence_id.dt))
            record["uid"] = _event_uid(calendar_id, ics_uid, key)
            record["rrule"] = ""  # an override is a single occurrence
            overrides.append(record)
            extra_exdates.setdefault(ics_uid, set()).add(key)
        else:
            record["uid"] = _event_uid(calendar_id, ics_uid)
            bases[ics_uid] = record

    for ics_uid, keys in extra_exdates.items():
        base = bases.get(ics_uid)
        if base and base["rrule"]:
            base["exdates"] |= keys

    if skipped:
        logger.info("ICS feed for %s: skipped %d unparseable events", calendar_id, skipped)
    return list(bases.values()) + overrides, feed_name


# ── Syncing ──────────────────────────────────────────────────────────────────

def _apply_records(db: Session, cal: CalendarCal, records: list[dict]) -> int:
    """Replace the calendar's events with ``records`` (upsert + prune)."""
    existing = {e.uid: e for e in db.query(CalendarEvent).filter(CalendarEvent.calendar_id == cal.id).all()}
    seen: set[str] = set()

    for rec in records:
        uid = rec["uid"]
        if uid in seen:
            continue  # duplicate UID in the feed -- first one wins
        seen.add(uid)
        exdates = json.dumps(sorted(rec["exdates"])) if rec["exdates"] else ""
        ev = existing.get(uid)
        if ev is None:
            ev = CalendarEvent(uid=uid, calendar_id=cal.id)
            db.add(ev)
        ev.summary = rec["summary"]
        ev.description = rec["description"]
        ev.location = rec["location"]
        ev.dtstart = rec["dtstart"]
        ev.dtend = rec["dtend"]
        ev.all_day = rec["all_day"]
        ev.is_utc = rec["is_utc"]
        ev.rrule = rec["rrule"]
        ev.recurrence_exdates = exdates

    for uid, ev in existing.items():
        if uid not in seen:
            db.delete(ev)
    return len(seen)


def _record_failure(db: Session, cal: CalendarCal, message: str) -> dict:
    """Discard any half-applied sync and store the error on the calendar."""
    db.rollback()
    cal.last_sync_error = message
    cal.last_sync_at = _utcnow()
    db.commit()
    logger.warning("ICS sync failed for %s (%s): %s", cal.id, cal.ics_url, message)
    return {"ok": False, "error": message}


def sync_calendar(db: Session, cal: CalendarCal, *, force: bool = False, adopt_name: bool = False) -> dict:
    """Refresh one subscription in place. Never raises; records the outcome.

    Returns a small result dict: ``{ok, count?, unchanged?, error?}``.
    """
    if not cal.ics_url:
        return {"ok": False, "error": "Not a subscribed calendar."}

    etag = None if force else cal.sync_etag
    modified = None if force else cal.sync_last_modified
    try:
        text, new_etag, new_modified = fetch_ics(cal.ics_url, etag, modified)
    except NotModified:
        cal.last_sync_at = _utcnow()
        cal.last_sync_error = None
        db.commit()
        return {"ok": True, "unchanged": True}
    except IcsError as e:
        return _record_failure(db, cal, str(e))

    try:
        records, feed_name = parse_ics(text, cal.id)
        count = _apply_records(db, cal, records)
    except IcsError as e:
        return _record_failure(db, cal, str(e))
    except Exception as e:  # a malformed feed should never take the service down
        logger.exception("Unexpected ICS parse failure for %s", cal.id)
        return _record_failure(db, cal, f"Could not read that feed ({e.__class__.__name__}).")

    if adopt_name and feed_name:
        cal.name = feed_name[:120]
    cal.sync_etag = new_etag
    cal.sync_last_modified = new_modified
    cal.last_sync_at = _utcnow()
    cal.last_sync_error = None
    db.commit()
    logger.info("ICS sync for %s (%s): %d events", cal.id, cal.name, count)
    return {"ok": True, "count": count}


def sync_due_calendars(db: Session) -> int:
    """Refresh every subscription whose last sync is older than the interval."""
    cutoff = _utcnow() - timedelta(minutes=REFRESH_MINUTES)
    due = [
        c for c in db.query(CalendarCal).filter(CalendarCal.ics_url.isnot(None)).all()
        if c.last_sync_at is None or c.last_sync_at <= cutoff
    ]
    for cal in due:
        sync_calendar(db, cal)
    return len(due)
