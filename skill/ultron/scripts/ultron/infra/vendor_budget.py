"""Run-wide request caps and 403/429 breakers per ATS vendor, shared by every HTTP client of a run."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from ultron.infra.http_errors import HostBlocked, RequestBudgetExceeded


class VendorBudget:
    """Requests and blocked answers per ATS vendor for one run, shared by every client (and stage) of that run.

    A multi-tenant vendor serves each customer from its own host (``acme.wd5.myworkdayjobs.com``), so per-host caps
    and breakers never bound the vendor as a whole. Here every host of a vendor counts toward one cap
    (``max_requests``) and one breaker. Each HTTP 429, including a retry, strikes for the rest of the run.
    Each 403 is a strike until the vendor next answers 2xx (a single private tenant must not block the vendor). ``block_threshold`` strikes block the vendor. ``on_change`` is
    called after every change (persistence).

    A vendor listed in ``cooldowns`` (vendor -> seconds) is blocked only for that long: its rate limit lifts by
    itself, so the next request after the pause clears its strikes. Each further pause in the run lasts twice as long
    as the one before, up to ``max_pause`` seconds, so a vendor that keeps rate-limiting gets two requests per ever
    longer pause instead of a block that also costs the later stages (campaign C16: Workable was blocked for the
    rest of the run after its third pause, and fetch lost the posting pages of a valid employer). Pause deadlines use
    the wall clock (``clock``), so they hold across stage processes.

    Inside ``guessing()`` (this thread's slug guesses) a 403 or 429 strikes nothing and stops the run's guesses on
    that vendor (``guess_stopped``) instead: in A/B session ab-fin6 two 429s to guessed Factorial slugs blocked
    Factorial before the sweep, and its known boards were never listed.
    """

    def __init__(
        self, *, max_requests: int | None, block_threshold: int = 2, state: Mapping[str, Any] | None = None,
        on_change: Callable[[VendorBudget], None] | None = None, max_requests_per_host: int | None = None,
        cooldowns: Mapping[str, float] | None = None, max_pause: float = 1800.0, clock: Callable[[], float] = time.time,
        strict_source_quarantine: bool = False,
    ) -> None:
        self.max_requests = max_requests
        self.block_threshold = block_threshold
        self.on_change = on_change
        state = state if isinstance(state, Mapping) else {}
        marker = state.get("session_marker")
        self._marker = marker if isinstance(marker, str) and len(marker) == 32 else ""
        self.strict_source_quarantine = strict_source_quarantine or state.get("strict_source_quarantine") is True
        self.requests: dict[str, int] = _int_map(state.get("requests"))
        self.max_requests_per_host = max_requests_per_host
        self.host_requests = _int_map(state.get("host_requests"))
        host_blocks = state.get("host_blocks")
        self.host_blocks: dict[str, dict] = {
            host: entry for host, entry in host_blocks.items() if isinstance(entry, dict)
        } if isinstance(host_blocks, Mapping) else {}
        self.rate_limited: dict[str, int] = _int_map(state.get("rate_limited"))
        self.forbidden_streak: dict[str, int] = _int_map(state.get("forbidden_streak"))
        blocked = state.get("blocked")
        self.blocked: set[str] = {v for v in blocked if isinstance(v, str)} if isinstance(blocked, list) else set()
        self.cooldowns = dict(cooldowns or {})
        self.max_pause = max_pause
        self._clock = clock
        paused = state.get("paused_until")
        self.paused_until: dict[str, float] = {
            str(k): float(v) for k, v in paused.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
        } if isinstance(paused, Mapping) else {}
        self.pauses: dict[str, int] = _int_map(state.get("pauses"))
        stopped = state.get("guess_stopped")
        self.guess_stopped: set[str] = {v for v in stopped if isinstance(v, str)} if isinstance(stopped, list) else set()
        self._guess = threading.local()  # ``active`` while this thread sends slug guesses
        # Clients in parallel threads may share one budget: its counters change under this lock.
        self._lock = threading.RLock()

    def session_marker(self) -> str:
        """Bind related interactive requests to this budget, persisting a marker only on first use."""
        with self._lock:
            if not self._marker:
                self._marker = uuid4().hex
                self._changed()
            return self._marker

    def to_dict(self) -> dict[str, Any]:
        """Export request, rate-limit, and block counters as a sorted dictionary."""
        return {
            **({"session_marker": self._marker} if self._marker else {}),
            "requests": dict(sorted(self.requests.items())),
            "rate_limited": dict(sorted(self.rate_limited.items())),
            "forbidden_streak": dict(sorted(self.forbidden_streak.items())),
            "blocked": sorted(self.blocked),
            **({"paused_until": dict(sorted(self.paused_until.items())), "pauses": dict(sorted(self.pauses.items()))}
               if self.pauses else {}),
            **({"guess_stopped": sorted(self.guess_stopped)} if self.guess_stopped else {}),
            **({"strict_source_quarantine": True} if self.strict_source_quarantine else {}),
            **({"host_requests": dict(sorted(self.host_requests.items())),
                "host_blocks": dict(sorted(self.host_blocks.items()))} if self.tracks_hosts else {}),
        }

    @property
    def tracks_hosts(self) -> bool:
        """Whether requests and quarantine are tracked separately for each host."""
        return self.strict_source_quarantine or self.max_requests_per_host is not None

    def check_host(self, host: str) -> None:
        """Refuse outbound traffic to an exhausted or quarantined host."""
        with self._lock:
            if host in self.host_blocks:
                raise HostBlocked(host)
            if self.max_requests_per_host is not None and self.host_requests.get(host, 0) >= self.max_requests_per_host:
                raise RequestBudgetExceeded("interactive search host budget exhausted", scope="host", host=host)

    def check_reserve(self, host: str, vendor: str | None, keep: int) -> None:
        """Decline optional work when it would spend a later read's host or vendor requests."""
        with self._lock:
            cap = self.max_requests_per_host
            if cap is not None and self.host_requests.get(host, 0) + keep >= cap:
                raise RequestBudgetExceeded("host requests reserved", scope="host", host=host, reserved=True)
            left = self.remaining(vendor) if vendor is not None else None
            if left is not None and left <= keep:
                raise RequestBudgetExceeded(
                    "vendor requests reserved", scope="vendor", host=host, vendor=vendor or "", reserved=True,
                )

    def charge_host(self, host: str) -> None:
        """Reserve a host request before dispatching it."""
        with self._lock:
            self.check_host(host)
            self.host_requests[host] = self.host_requests.get(host, 0) + 1
            self._changed()

    def block_host(self, host: str, method: str, url: str, status: int, retry_after: float | None) -> None:
        """Quarantine an access-denied or challenged host and retain bounded diagnostic fields."""
        with self._lock:
            self.host_blocks.setdefault(host, {
                "status": status, "method": method, "endpoint": _endpoint_kind(url),
                "host_attempt": self.host_requests.get(host, 0), "retry_after_seconds": retry_after,
            })
            self._changed()

    def strikes(self, vendor: str) -> int:
        """Return total rate-limit and consecutive forbidden strikes for ``vendor``."""
        return self.rate_limited.get(vendor, 0) + self.forbidden_streak.get(vendor, 0)

    @contextmanager
    def guessing(self) -> Iterator[None]:
        """Treat this thread's requests as slug guesses: answers that would strike the vendor stop its guesses."""
        self._guess.active = True
        try:
            yield
        finally:
            self._guess.active = False

    def is_blocked(self, vendor: str) -> bool:
        """Return True if ``vendor`` is blocked, or paused and its pause has not ended yet (or, while guessing, its
        guesses were stopped)."""
        with self._lock:
            if vendor in self.blocked or (vendor in self.guess_stopped and getattr(self._guess, "active", False)):
                return True
            until = self.paused_until.get(vendor)
            if until is None:
                return False
            if self._clock() < until:
                return True
            # The pause is over: the vendor gets a fresh breaker.
            del self.paused_until[vendor]
            self.rate_limited[vendor] = 0
            self.forbidden_streak[vendor] = 0
            self._changed()
            return False

    def pause_remaining(self, vendor: str) -> float | None:
        """Seconds left of ``vendor``'s current pause, or ``None`` when it is not paused or blocked for the run."""
        with self._lock:
            until = self.paused_until.get(vendor)
            if vendor in self.blocked or until is None:
                return None
            return max(0.0, until - self._clock())

    def blocked_vendors(self) -> list[str]:
        """Vendors blocked for the rest of the run or paused right now."""
        with self._lock:
            return sorted({*self.blocked, *(v for v in list(self.paused_until) if self.is_blocked(v))})

    def remaining(self, vendor: str) -> int | None:
        """Return remaining request budget for ``vendor``, or None if unlimited."""
        if self.max_requests is None:
            return None
        return max(0, self.max_requests - self.requests.get(vendor, 0))

    def charge(self, vendor: str, *, host: str | None = None) -> None:
        """Reserve a vendor request and its optional interactive host request together."""
        with self._lock:
            if host is not None:
                self.check_host(host)
                self.host_requests[host] = self.host_requests.get(host, 0) + 1
            self.requests[vendor] = self.requests.get(vendor, 0) + 1
            self._changed()

    def record(self, vendor: str, status: int) -> None:
        """Record one HTTP response before another request to this vendor can be sent."""
        with self._lock:
            self._record(vendor, status)

    def _record(self, vendor: str, status: int) -> None:
        if status in (403, 429) and getattr(self._guess, "active", False):
            self.guess_stopped.add(vendor)
            self._changed()
            return
        changed = False
        if status == 429:
            self.rate_limited[vendor] = self.rate_limited.get(vendor, 0) + 1
            changed = True
        if status == 403:
            self.forbidden_streak[vendor] = self.forbidden_streak.get(vendor, 0) + 1
            changed = True
        elif 200 <= status < 300 and self.forbidden_streak.get(vendor):
            # A successful response clears the 403 streak.
            self.forbidden_streak[vendor] = 0
            changed = True
        if not changed:
            return
        if self.strikes(vendor) >= self.block_threshold and vendor not in self.paused_until:
            if vendor in self.cooldowns:
                done = self.pauses.get(vendor, 0)
                self.pauses[vendor] = done + 1
                length = min(self.max_pause, float(self.cooldowns[vendor]) * 2 ** min(done, 16))
                self.paused_until[vendor] = self._clock() + length
            else:
                self.blocked.add(vendor)
        self._changed()

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change(self)


def _endpoint_kind(url: str) -> str:
    path = urlsplit(url).path
    for prefix in ("/wday/cxs/", "/posting-api/", "/api/", "/v1/", "/jobs/api/"):
        if path.startswith(prefix):
            return prefix + "{path}"
    return "/{path}"


def _int_map(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
