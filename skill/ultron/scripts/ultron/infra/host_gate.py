"""Shared request pacing and exact-host scope for concurrent HTTP clients."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from math import isfinite


def normalize_host(host: str) -> str:
    """Normalize an exact hostname key for comparison."""
    return host.strip().lower().rstrip(".")


class HostGate:
    """Shared by clients running in parallel threads: one request at a time per host, spaced across all of them.

    It shares exact-host policies and adaptive vendor delays across clients.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self.vendor_delays: dict[str, float] = {}
        self._scoped_hosts: set[str] = set()
        self._scoped_vendors: dict[str, str] = {}
        self._host_interval_floors: dict[str, float] = {}

    def require_scoped_hosts(self, hosts: Iterable[str]) -> None:
        """Require an explicit, exact host scope before requesting these hosts."""
        with self._guard:
            self._scoped_hosts.update(normalize_host(host) for host in hosts)

    def requires_scoped_host(self, host: str) -> bool:
        """Return whether this exact hostname requires an explicit scope."""
        with self._guard:
            return normalize_host(host) in self._scoped_hosts

    def register_scoped_vendor(self, host: str, vendor: str) -> None:
        """Associate a verified hostname with its vendor and require explicit scope."""
        host = normalize_host(host)
        if not host or not vendor:
            raise ValueError("scoped vendor registration requires a hostname and vendor")
        with self._guard:
            if self._scoped_vendors.setdefault(host, vendor) != vendor:
                raise ValueError("conflicting scoped vendor registration")
            self._scoped_hosts.add(host)

    def scoped_vendor(self, host: str) -> str | None:
        """Return the verified vendor of an exact hostname."""
        with self._guard:
            return self._scoped_vendors.get(normalize_host(host))

    def require_host_interval(self, host: str, interval: float) -> None:
        """Raise the minimum request spacing for this exact host."""
        if not isfinite(interval) or interval < 0:
            raise ValueError("host interval must be finite and non-negative")
        host = normalize_host(host)
        # A request already holding this lock finishes before the floor changes.
        with self.lock_for(host), self._guard:
            self._host_interval_floors[host] = max(interval, self._host_interval_floors.get(host, 0.0))

    def host_interval_floor(self, host: str) -> float:
        """Return the exact hostname's configured minimum interval."""
        with self._guard:
            return self._host_interval_floors.get(normalize_host(host), 0.0)

    def lock_for(self, host: str) -> threading.Lock:
        """The lock of ``host`` (created on first use)."""
        with self._guard:
            return self._locks.setdefault(host, threading.Lock())

    def space(self, host: str, interval: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        """Wait until ``interval`` seconds have passed since the last request to ``host`` by any client."""
        last = self._last.get(host)
        if last is not None and interval > 0:
            wait = interval - (clock() - last)
            if wait > 0:
                sleep(wait)
        self._last[host] = clock()

    def mark_sent(self, keys: Iterable[str], when: float) -> None:
        """Stamp the actual request time under the caller's host and vendor locks."""
        for key in keys:
            self._last[key] = when
