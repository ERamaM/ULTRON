"""Per-source API request limits from the job sources' terms, counted across runs, commands and processes.

Every HTTP attempt (retries included) to a limited source's API goes through ``charge_api_request``, the request
gate of the clients ``http_factory`` builds. Each attempt is recorded in a request log in the cache folder, under a
cross-process file lock and with atomic replacement. When that log cannot be read or written, the source gets no
request (fail closed): ``QuotaStateError``. A request past the limit is not sent: ``RateLimited``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from ultron.infra import home
from ultron.infra.file_lock import open_file_lock
from ultron.infra.fs import atomic_write_text
from ultron.infra.http_errors import RequestBudgetExceeded

CACHE_DIR = ("toolkit", "cache")
# API requests each source's terms allow: host -> (requests, window, pass), in seconds. A pass opens with the first
# request after the previous pass's window ended; up to ``requests`` (counted over any ``window``) may be sent
# while the pass is open, then none until the window that began with the pass ends.
# Remotive: at most 2 a minute. Jobicy: one automated pass an hour, of at most 5 requests (its RSS feed, its v2
# feed and three role queries) within 15 minutes. Himalayas allows 60 a minute with a key and fewer without one;
# ULTRON sends none, so it stays at 20; one role search sends it at most 6 (``role_search``), so other commands
# in the same minute still get some.
REQUEST_LIMITS: dict[str, tuple[int, float, float]] = {
    "remotive.com": (2, 60.0, 60.0),
    "jobicy.com": (5, 3600.0, 900.0),
    "himalayas.app": (20, 60.0, 60.0),
}
# The API and feed endpoints of each limited host (path, plus ``?query`` when it has one): only these count. The
# sources' listing pages, which ``inspect`` reads, are not API requests.
API_PREFIXES: dict[str, tuple[str, ...]] = {
    "remotive.com": ("/api/",),
    "jobicy.com": ("/api/", "/feed", "/?feed="),
    "himalayas.app": ("/jobs/api",),
}
REQUEST_LOG = "request_log.json"
REQUEST_LOCK = "request_log.lock"
RATE_LIMITED = "rate_limited"
QUOTA_STATE_ERROR = "quota_state_error"


class RateLimited(RequestBudgetExceeded):
    """A request the source's limit does not allow yet: it is not sent."""

    def __init__(self, host: str) -> None:
        super().__init__(f"request limit reached for {host}", scope="source", host=host)


class QuotaStateError(RequestBudgetExceeded):
    """The request log cannot be read or written, so the source gets no request."""

    def __init__(self, host: str) -> None:
        super().__init__(f"request log unavailable for {host}", scope="quota_state", host=host)


class _CorruptLog(Exception):
    """The request log, or one host's entry in it, is not what ULTRON writes."""


def limited_host(host: str | None) -> str:
    """``host`` as the key of ``REQUEST_LIMITS`` (lowercase, without ``www.`` or a trailing dot)."""
    return (host or "").casefold().rstrip(".").removeprefix("www.")


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _load(path: Path) -> dict:
    """The log at ``path`` (``{}`` when missing); ``_CorruptLog`` when unparsable. Other read errors propagate."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _CorruptLog from exc
    if not isinstance(data, dict):
        raise _CorruptLog
    return data


def _host_state(entry: object, now: float) -> tuple[float | None, list[float]]:
    """``(pass start, request times)`` of one host's entry; times after ``now`` (clock set back) count as ``now``."""
    if entry is None:
        return None, []
    opened, stamps = (None, entry) if isinstance(entry, list) else (
        (entry.get("pass"), entry.get("sent")) if isinstance(entry, dict) else (None, None))
    if not isinstance(stamps, list) or not all(map(_is_number, stamps)) or not (opened is None or _is_number(opened)):
        raise _CorruptLog
    sent = [min(float(stamp), now) for stamp in stamps]
    if opened is None:
        return (min(sent) if sent else None), sent
    return min(float(opened), now), sent


def _dated_after(entry: object, now: float) -> bool:
    """Whether a valid host entry holds a time after ``now`` (the clock was set back since it was written)."""
    stamps = entry if isinstance(entry, list) else [entry.get("pass") or 0, *(entry.get("sent") or [])]
    return any(stamp > now for stamp in stamps)


def _admit(limit: tuple[int, float, float], opened: float | None, stamps: list[float], now: float,
           count: int) -> dict | None:
    """The host's new entry when ``count`` requests fit now, else ``None``."""
    allowed, window, open_for = limit
    sent = [stamp for stamp in stamps if now - stamp < window]
    if opened is None or now - opened >= window:
        opened = now  # the previous pass's window has ended: this request opens a new pass
    if now - opened > open_for or len(sent) + count > allowed:
        return None
    return {"pass": opened, "sent": [*sent, *[now] * count]}


def _saturated(limit: tuple[int, float, float], now: float) -> dict:
    """An entry that allows no request until the host's window has passed: the fail-closed state."""
    return {"pass": now, "sent": [now] * limit[0]}


@contextmanager
def _locked_log() -> Iterator[Path]:
    folder = home.ultron_home().joinpath(*CACHE_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    with closing(open_file_lock(folder / REQUEST_LOCK, exclusive=True)):
        yield folder / REQUEST_LOG


def _decide(path: Path, key: str, count: int, *, record: bool) -> bool:
    now = time.time()
    limit = REQUEST_LIMITS[key]
    try:
        log = _load(path)
    except _CorruptLog:  # unreadable history: every limited source waits a full window
        atomic_write_text(path, json.dumps({host: _saturated(lim, now) for host, lim in REQUEST_LIMITS.items()}))
        return False
    try:
        opened, stamps = _host_state(log.get(key), now)
    except _CorruptLog:
        atomic_write_text(path, json.dumps({**log, key: _saturated(limit, now)}))
        return False
    entry = _admit(limit, opened, stamps, now, count)
    if record and entry is not None:
        atomic_write_text(path, json.dumps({**log, key: entry}))
    elif opened is not None and (record or _dated_after(log.get(key), now)):
        # The host's state is kept with claims dated after a clock change set back to now, so they expire.
        kept = {"pass": opened, "sent": [stamp for stamp in stamps if now - stamp < limit[1]]}
        atomic_write_text(path, json.dumps({**log, key: kept}))
    return entry is not None


def _check(host: str, count: int, *, record: bool) -> bool:
    key = limited_host(host)
    if key not in REQUEST_LIMITS:
        return True
    try:
        with _locked_log() as path:
            return _decide(path, key, count, record=record)
    except (OSError, sqlite3.Error) as exc:
        raise QuotaStateError(key) from exc


def claim_request(host: str, count: int = 1) -> bool:
    """Whether ``count`` API requests to ``host`` fit its limit now; when they do, they are recorded as sent.

    Hosts without a limit always fit and are not recorded. A corrupt log or host entry fits nothing, and is reset
    so the source waits one full window. ``QuotaStateError`` when the log cannot be read or written.
    """
    return _check(host, count, record=True)


def has_room(host: str, count: int = 1) -> bool:
    """Whether ``count`` API requests to ``host`` would fit its limit now, without recording them."""
    return _check(host, count, record=False)


def is_api_request(url: str) -> bool:
    """Whether ``url`` is an API or feed request to a host with a request limit."""
    try:
        parts = urlsplit(url)
        key = limited_host(parts.hostname)
    except ValueError:
        return False
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    return key in REQUEST_LIMITS and target.startswith(API_PREFIXES.get(key, ("/",)))


def charge_api_request(url: str) -> None:
    """Request gate for ``HttpClient``: record one attempt to a limited API, or refuse it before it is sent.

    Raises ``RateLimited`` past the limit and ``QuotaStateError`` when the request log is unusable.
    """
    if is_api_request(url):
        host = limited_host(urlsplit(url).hostname)
        if not claim_request(host):
            raise RateLimited(host)
