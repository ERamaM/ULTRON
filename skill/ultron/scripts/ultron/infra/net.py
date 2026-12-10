"""Safe HTTP client: SSRF checks on every hop, request budgets, throttling, retries, size cap."""

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from concurrent.futures import Future, wait
from contextlib import ExitStack, contextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime
from functools import lru_cache
from types import TracebackType
from typing import Any, Self
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from ultron import __version__
from ultron.infra.host_gate import HostGate, normalize_host
from ultron.infra.pinned_transport import MAX_PINNED_ATTEMPTS, PINNED_ADDRESSES, PinnedTransport
from ultron.infra.urlpolicy import Resolver, URLRejected, admit_url, resolve_public_addresses

USER_AGENT = f"ULTRON/{__version__}"
MAX_REDIRECTS = 5
MAX_ATTEMPTS = 3
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 10.0
# Adaptive per-host delay: a 429 doubles it (at least 5s, at most 15s); each 2xx lowers it by 0.5s.
HOST_BACKOFF_MIN = 5.0
HOST_BACKOFF_MAX = 15.0
HOST_BACKOFF_DECAY = 0.5
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_DNS_SLOTS = threading.BoundedSemaphore(16)

@lru_cache(maxsize=4)
def _proxy_tls_context(cafile: str | None) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=cafile) if cafile else httpx.create_ssl_context(trust_env=False)


class _PinnedProxyBackend(httpcore.SyncBackend):
    """Dial pre-resolved proxy IPs so proxy connections never perform a second unbounded DNS lookup."""

    def __init__(self, proxy_host: str, addresses: tuple[str, ...]) -> None:
        self._proxy_host = proxy_host
        self._addresses = addresses

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        targets = self._addresses if host == self._proxy_host else (host,)
        for index, target in enumerate(targets):
            try:
                return super().connect_tcp(
                    target, port, timeout=timeout, local_address=local_address, socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                if index == len(targets) - 1:
                    raise
        raise httpcore.ConnectError("no proxy addresses available")  # pragma: no cover


def _parse_proxy_url(proxy: str) -> tuple[httpx.URL, str, int]:
    try:
        proxy_url = httpx.URL(proxy)
        if proxy_url.scheme not in {"http", "https"} or not proxy_url.host:
            raise ValueError
        host = proxy_url.raw_host.decode("ascii")
        port = proxy_url.port or (443 if proxy_url.scheme == "https" else 80)
        return proxy_url, host, port
    except (ValueError, UnicodeError, httpx.InvalidURL):
        # Do not expose a proxy URL which may contain a password.
        raise HttpError("invalid proxy URL or CA file") from None


def _resolve_proxy_addresses(host: str, port: int, resolver: Resolver | None = None) -> tuple[str, ...]:
    try:
        return (str(ipaddress.ip_address(host)),)
    except ValueError:
        pass
    try:
        if resolver is not None:
            raw = tuple(resolver(host, port))
        else:
            raw = tuple(row[4][0] for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    except OSError:
        raise HttpError("proxy DNS resolution failed") from None
    ordered = sorted(dict.fromkeys(raw), key=lambda value: ipaddress.ip_address(value).version)[:MAX_PINNED_ATTEMPTS]
    if not ordered:
        raise HttpError("proxy DNS resolution failed")
    return tuple(ordered)


def _proxy_http_client(
    proxy: str, cafile: str | None, *, proxy_addresses: tuple[str, ...] | None = None,
) -> httpx.Client:
    proxy_url, host, _port = _parse_proxy_url(proxy)
    try:
        context = _proxy_tls_context(cafile)
        transport = httpx.HTTPTransport(
            proxy=httpx.Proxy(proxy_url, ssl_context=context if proxy_url.scheme == "https" else None),
            verify=context, trust_env=False, retries=0,
        )
        if proxy_addresses:
            transport._pool._network_backend = _PinnedProxyBackend(host, proxy_addresses)
        return httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False, headers={"User-Agent": USER_AGENT},
        )
    except (ValueError, OSError, httpx.InvalidURL):
        # Do not expose a proxy URL which may contain a password.
        raise HttpError("invalid proxy URL or CA file") from None


def run_bounded[T](
    operation: Callable[[], T], *, slots: threading.BoundedSemaphore,
    remaining: Callable[[], float], timeout_error: Callable[[], Exception],
) -> T:
    """Wait within the caller's budget for blocking I/O, with a cap on outstanding operations."""
    if not slots.acquire(timeout=remaining()):
        raise timeout_error()
    result: Future[T] = Future()

    def run() -> None:
        try:
            remaining()
            result.set_result(operation())
        except Exception as error:  # noqa: BLE001 - propagate worker failures to the waiting caller
            result.set_exception(error)
        finally:
            if not result.done():
                result.set_exception(RuntimeError("bounded operation stopped without a result"))
            slots.release()

    # The OS call may outlive the caller. It keeps its slot until it exits and never holds up process shutdown.
    try:
        threading.Thread(target=run, daemon=True).start()
    except Exception:
        slots.release()
        raise
    if not wait((result,), timeout=remaining()).done:
        raise timeout_error()
    remaining()
    return result.result()


class RequestBudgetExceeded(RuntimeError):
    """Raised when the global or per-host request budget is spent.

    ``scope`` is ``"global"``, ``"host"`` (then ``host`` names the host) or ``"vendor"`` (then ``vendor`` names
    the ATS vendor whose run budget is spent and ``host`` the tenant host that was about to be called).
    """

    def __init__(self, message: str = "", *, scope: str = "global", host: str = "", vendor: str = "") -> None:
        super().__init__(message)
        self.scope = scope
        self.host = host
        self.vendor = vendor


class HttpError(RuntimeError):
    """Raised when an HTTP request fails transport, TLS, status, or size checks."""
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class HostBlocked(HttpError):
    """The host answered 403/429 ``block_threshold`` times in a row; no further request is sent to it."""

    def __init__(self, host: str, message: str = "") -> None:
        super().__init__(message or f"host_blocked: {host}")
        self.host = host


class VendorBlocked(HostBlocked):
    """Hosts of this ATS vendor answered 403/429 too often in this run; no host of the vendor is called again.

    ``host`` is the host that was about to be called; ``vendor`` names the blocked vendor."""

    def __init__(self, vendor: str, host: str) -> None:
        super().__init__(host, f"vendor_blocked: {vendor}")
        self.vendor = vendor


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
    ) -> None:
        self.max_requests = max_requests
        self.block_threshold = block_threshold
        self.on_change = on_change
        state = state if isinstance(state, Mapping) else {}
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

    def to_dict(self) -> dict[str, Any]:
        """Export request, rate-limit, and block counters as a sorted dictionary."""
        return {
            "requests": dict(sorted(self.requests.items())),
            "rate_limited": dict(sorted(self.rate_limited.items())),
            "forbidden_streak": dict(sorted(self.forbidden_streak.items())),
            "blocked": sorted(self.blocked),
            **({"paused_until": dict(sorted(self.paused_until.items())), "pauses": dict(sorted(self.pauses.items()))}
               if self.pauses else {}),
            **({"guess_stopped": sorted(self.guess_stopped)} if self.guess_stopped else {}),
            **({"host_requests": dict(sorted(self.host_requests.items())),
                "host_blocks": dict(sorted(self.host_blocks.items()))} if self.max_requests_per_host is not None else {}),
        }

    def check_host(self, host: str) -> None:
        """Refuse outbound traffic to an exhausted or blocked host in this interactive search."""
        with self._lock:
            if host in self.host_blocks:
                raise HostBlocked(host)
            if self.max_requests_per_host is not None and self.host_requests.get(host, 0) >= self.max_requests_per_host:
                raise RequestBudgetExceeded("interactive search host budget exhausted", scope="host", host=host)

    def charge_host(self, host: str) -> None:
        """Reserve a host request before dispatching it."""
        with self._lock:
            self.check_host(host)
            self.host_requests[host] = self.host_requests.get(host, 0) + 1
            self._changed()

    def block_host(self, host: str, method: str, url: str, status: int, retry_after: float | None) -> None:
        """Quarantine a host on its first 403 or 429 and retain only bounded diagnostic fields."""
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


def _is_transient(exc: HttpError, method: str) -> bool:
    """Connect failures never reached the server, so any method may retry; read timeouts only for safe methods."""
    cause = exc.__cause__
    if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    return isinstance(cause, httpx.ReadTimeout) and method in {"GET", "HEAD"}


def _retry_after(response: httpx.Response, now: float, *, cap: float = MAX_RETRY_AFTER) -> float | None:
    """Seconds from ``Retry-After`` (delta-seconds or HTTP-date against wall-clock ``now``), capped."""
    raw = (response.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        try:
            when = parsedate_to_datetime(raw)
            if when.tzinfo is None:  # "-0000" zone: RFC 5322 says UTC
                when = when.replace(tzinfo=UTC)
            value = max(when.timestamp() - now, 0.0)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    if not value >= 0:  # NaN or negative delta-seconds
        return None
    return min(value, cap)


def _wire_target(url: str) -> tuple[httpx.URL, str]:
    """The URL HTTPX sends for ``url`` and the ASCII host it connects to and sends as SNI/Host.

    The host is IDNA2008-encoded ("xn--fa-hia.de", not Python's "fass.de") with Unicode dots (U+3002, U+FF0E,
    U+FF61) mapped to ASCII ones; ``URLRejected`` when HTTPX refuses the host.
    """
    try:
        request_url = httpx.URL(url)
        return request_url, request_url.raw_host.decode("ascii")
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise URLRejected("invalid_url") from exc


def _decode_body(raw: bytes, declared: str | None) -> str:
    """UTF-8 strict first (a wrong declared charset must not produce mojibake), then the declared one, then cp1252."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.reason == "unexpected end of data":  # body truncated mid-character: still UTF-8
            return raw[: exc.start].decode("utf-8")
    if not declared:
        return raw.decode("cp1252", errors="replace")
    if declared.lower().replace("_", "-") in {"utf-8", "utf8"}:
        return raw.decode("utf-8", errors="replace")
    try:
        return raw.decode(declared)
    except (LookupError, UnicodeDecodeError):
        return raw.decode("cp1252", errors="replace")


TOP_HOSTS_REPORTED = 5
_VENDOR_KEY = "vendor:"  # throttle/delay key prefix for a vendor; never a hostname (hostnames have no colon)


def top_hosts(*counts: Mapping[str, int], limit: int = TOP_HOSTS_REPORTED) -> list[dict[str, Any]]:
    """The ``limit`` hosts with most requests over one or more per-host counts, busiest first (ties by name)."""
    merged: dict[str, int] = {}
    for count in counts:
        for host, requests in count.items():
            merged[host] = merged.get(host, 0) + requests
    ranked = sorted(merged.items(), key=lambda item: (-item[1], item[0]))
    return [{"host": host, "requests": requests} for host, requests in ranked[:limit]]


class HttpClient:
    """SSRF-guarded, budget-limited HTTP client wrapping a pinned transport."""
    def __init__(
        self,
        *,
        max_requests: int,
        max_requests_per_host: int,
        max_bytes: int = 5_000_000,
        timeout: float = 20.0,
        deadline: float | None = None,
        require_https: bool = False,
        min_interval_per_host: float = 0.5,
        gate: HostGate | None = None,
        transport: httpx.BaseTransport | None = None,
        resolver: Resolver | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        block_threshold: int | None = None,
        vendor_of: Callable[[str], str | None] | None = None,
        vendor_budget: VendorBudget | None = None,
        vendor_share: float = 1.0,
        vendor_base: Mapping[str, int] | None = None,
        vendor_limit: float = 1.0,
        min_interval_per_vendor: float = 0.0,
        vendor_intervals: Mapping[str, float] | None = None,
        proxy_url: str | None = None,
        proxy_ca_file: str | None = None,
        proxy_fallback_hosts: Collection[str] = (),
        proxy_resolver: Resolver | None = None,
        denied_domains: Collection[str] = (),
        request_gate: Callable[[str], None] | None = None,
    ) -> None:
        # With a threshold, a host whose consecutive 403/429 streak reached it gets no more requests from this
        # client: no retry, no redirect hop and no fallback call to it (they raise HostBlocked instead).
        self.block_threshold = block_threshold
        # Hosts (and their subdomains) this client never contacts, on the first request or on any redirect hop.
        self._denied_domains = tuple(d.strip().lower().rstrip(".") for d in denied_domains if d.strip())
        # Called with the URL before every attempt (each retry and redirect hop included), right before it is sent:
        # it may raise to refuse the attempt (per-source request limits kept outside this module).
        self._request_gate = request_gate
        self.max_requests = max_requests
        self.max_requests_per_host = max_requests_per_host
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.deadline = deadline
        self.require_https = require_https
        self.min_interval_per_host = min_interval_per_host
        self._gate = gate
        self._host_policies = gate if gate is not None else HostGate()
        self.requests_made = 0
        self._resolver = resolver
        self._sleep = sleep
        self._clock = clock
        self._wall_clock = wall_clock
        self._per_host: dict[str, int] = {}
        self._last_request: dict[str, float] = {}
        self._host_delay: dict[str, float] = {}
        self._block_streak: dict[str, int] = {}
        self._validated: dict[str, tuple[str, ...]] = {}  # hostname -> addresses validated for the current hop
        # Vendor level (``vendor_of`` maps a host to its ATS vendor, or None): the run-wide ``vendor_budget`` caps and
        # blocks every tenant host of a vendor together; this client stops at ``vendor_share`` of the run's cap.
        # Requests to hosts of one vendor are also spaced by the vendor's interval, whichever tenant they go to.
        self._vendor_of = vendor_of
        self.vendor_budget = vendor_budget
        self.vendor_share = vendor_share
        # With ``vendor_base`` (the run's spend per vendor when this client was built), ``vendor_share`` counts from
        # that spend instead of from zero, never past ``vendor_limit`` of the cap.
        self._vendor_base = dict(vendor_base) if vendor_base is not None else None
        self.vendor_limit = vendor_limit
        self._interactive_budget = (
            vendor_budget if vendor_budget is not None and vendor_budget.max_requests_per_host is not None else None
        )
        self.min_interval_per_vendor = min_interval_per_vendor
        self._vendor_intervals = dict(vendor_intervals or {})
        self._vendor_spent: dict[str, int] = {}
        # Opt-in HTTPS proxy fallback for explicitly allowlisted hosts when local DNS fails.
        # Mock/injected transports never touch an external proxy.
        raw_proxy = (proxy_url or "").strip() if transport is None else ""
        raw_ca = (proxy_ca_file or "").strip() if raw_proxy else ""
        self._proxy_url: str | None = raw_proxy or None
        self._proxy_ca: str | None = raw_ca or None
        self._proxy_fallback_hosts: frozenset[str] = frozenset(proxy_fallback_hosts) if raw_proxy else frozenset()
        self._proxy_resolver = proxy_resolver
        self._proxy_client: httpx.Client | None = None
        self._proxy_lock = threading.Lock()
        # Threads may share one client: the global and per-host counters are checked and charged under this lock.
        self._counter_lock = threading.Lock()
        self._client = httpx.Client(
            # An injected transport (tests) sees the logical URL; the pinned addresses travel in the extension.
            transport=PinnedTransport() if transport is None else transport,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP transport pools."""
        try:
            self._client.close()
        finally:
            with self._proxy_lock:
                if self._proxy_client is not None:
                    self._proxy_client.close()
                    self._proxy_client = None

    # -- internals -------------------------------------------------------

    def _remaining(self, maximum: float) -> float:
        if self.deadline is None:
            return maximum
        remaining = self.deadline - self._clock()
        if remaining <= 0:
            raise RequestBudgetExceeded("request time budget exhausted")
        return min(remaining, maximum)

    def wait(self, seconds: float) -> None:
        """Sleep ``seconds`` with this client's sleep function (tests replace it), e.g. until a vendor pause ends."""
        self._sleep(seconds)

    def _budget_sleep(self, seconds: float) -> None:
        if self._remaining(seconds) < seconds:
            raise RequestBudgetExceeded("request time budget exhausted during retry or throttling")
        self._sleep(seconds)

    def _lock_host(self, stack: ExitStack, key: str) -> None:
        lock = self._host_policies.lock_for(key)
        if self.deadline is None:
            stack.enter_context(lock)
        elif lock.acquire(timeout=self._remaining(threading.TIMEOUT_MAX)):
            stack.callback(lock.release)
        else:
            raise RequestBudgetExceeded("request time budget exhausted while waiting for the host")

    def _check_budget(self, host: str) -> None:
        """Refuse an attempt this client's global, per-host or interactive host budget has no room for."""
        if self.requests_made >= self.max_requests:
            raise RequestBudgetExceeded(f"global request budget of {self.max_requests} exhausted", scope="global")
        if self._per_host.get(host, 0) >= self.max_requests_per_host:
            raise RequestBudgetExceeded(f"request budget of {self.max_requests_per_host} exhausted for {host}", scope="host", host=host)
        if self._interactive_budget is not None:
            self._interactive_budget.check_host(host)

    def _charge(self, host: str) -> None:
        self.requests_made += 1
        self._per_host[host] = self._per_host.get(host, 0) + 1

    def vendor_for(self, host: str) -> str | None:
        """The ATS vendor ``host`` belongs to, when a vendor budget applies to this client."""
        if self.vendor_budget is None:
            return None
        return self._host_policies.scoped_vendor(host) or (self._vendor_of(host) if self._vendor_of is not None else None)

    def register_scoped_vendor(self, host: str, vendor: str) -> None:
        """Apply vendor pacing, budgets and breakers to an exact DNS-verified hostname."""
        self._host_policies.register_scoped_vendor(host, vendor)

    def vendor_allowance(self, vendor: str) -> int | None:
        """Requests this client may still send to ``vendor`` (``None``: no vendor budget applies).

        ``vendor_share`` is a ceiling on the run's total: this client sends nothing more to the vendor once the run
        has spent ``vendor_share`` of the cap (stages before fetch stop at half, so fetch always keeps a part). With
        ``vendor_base`` the share is counted from the spend the client started with, up to ``vendor_limit`` of the
        cap, so a stage keeps its own part whatever earlier stages spent."""
        budget = self.vendor_budget
        if budget is None or budget.max_requests is None:
            return None
        ceiling = int(budget.max_requests * self.vendor_share)
        if self._vendor_base is not None:
            ceiling = min(int(budget.max_requests * self.vendor_limit), self._vendor_base.get(vendor, 0) + ceiling)
        return max(0, ceiling - budget.requests.get(vendor, 0))

    def requests_by_vendor(self) -> dict[str, int]:
        """Requests this client sent to each ATS vendor (a copy)."""
        return dict(self._vendor_spent)

    def vendors_blocked(self) -> list[str]:
        """Vendors the run's breaker has blocked so far."""
        return self.vendor_budget.blocked_vendors() if self.vendor_budget is not None else []

    def requests_by_host(self) -> dict[str, int]:
        """Requests charged so far, per host (a copy)."""
        return dict(self._per_host)

    def require_scoped_hosts(self, hosts: Iterable[str]) -> None:
        """Require an explicit, exact host scope before requesting these hosts."""
        self._host_policies.require_scoped_hosts(hosts)

    def requires_scoped_host(self, host: str) -> bool:
        """Return whether this exact hostname requires an explicit scope."""
        return self._host_policies.requires_scoped_host(host)

    def require_host_interval(self, host: str, interval: float) -> None:
        """Raise the exact hostname's request spacing in this client's policy."""
        self._host_policies.require_host_interval(host, interval)

    def host_delay(self, host: str) -> float:
        """Current minimum spacing between requests to ``host`` (adapts to 429 and 2xx responses)."""
        base = self._base_interval(host)
        return max(base, self._delays_for(host).get(host, base))

    def _delays_for(self, key: str) -> dict[str, float]:
        if self._gate is not None and key.startswith(_VENDOR_KEY):
            return self._gate.vendor_delays
        return self._host_delay

    def _base_interval(self, key: str) -> float:
        if key.startswith(_VENDOR_KEY):
            return self._vendor_intervals.get(key[len(_VENDOR_KEY):], self.min_interval_per_vendor)
        return max(self.min_interval_per_host, self._host_policies.host_interval_floor(key))

    def block_streak(self, host: str) -> int:
        """Consecutive 403/429 responses from ``host``, counting every attempt (retries included)."""
        return self._block_streak.get(host, 0)

    def _adapt_host_delay(self, host: str, status: int) -> None:
        self._block_streak[host] = self._block_streak.get(host, 0) + 1 if status in (403, 429) else 0
        self._adapt_delay(host, status)

    def _adapt_response_delays(self, host: str, vendor: str | None, status: int) -> None:
        if vendor is not None and status == 429 and vendor in self.vendor_budget.cooldowns:
            # The vendor's own pause handles its rate limit: the host breaker must not outlast that pause.
            self._adapt_delay(host, status)
        else:
            self._adapt_host_delay(host, status)
        if vendor is not None:
            self._adapt_delay(_VENDOR_KEY + vendor, status)

    def _adapt_delay(self, host: str, status: int) -> None:
        current = self.host_delay(host)
        delays = self._delays_for(host)
        if status == 429:
            delays[host] = min(HOST_BACKOFF_MAX, max(HOST_BACKOFF_MIN, current * 2.0))
        elif 200 <= status < 300 and current > self._base_interval(host):
            delays[host] = max(self._base_interval(host), current - HOST_BACKOFF_DECAY)

    def _throttle(self, *keys: str) -> None:
        """One wait until every key's spacing has passed (host and vendor), then stamp all keys with the send time."""
        now = self._clock()
        wait = 0.0
        for key in keys:
            last = self._last_request.get(key)
            interval = self.host_delay(key)
            if last is not None and interval > 0:
                wait = max(wait, interval - (now - last))
        if wait > 0:
            self._budget_sleep(wait)
        sent = self._clock()
        for key in keys:
            self._last_request[key] = sent

    def _resolve_proxy_host(self, host: str, port: int) -> tuple[str, ...]:
        def resolve() -> tuple[str, ...]:
            return _resolve_proxy_addresses(host, port, resolver=self._proxy_resolver)

        if self.deadline is None:
            return resolve()
        return run_bounded(
            resolve, slots=_DNS_SLOTS, remaining=lambda: self._remaining(threading.TIMEOUT_MAX),
            timeout_error=lambda: RequestBudgetExceeded("request time budget exhausted while resolving proxy host"),
        )

    def _get_proxy_client(self) -> httpx.Client:
        with self._proxy_lock:
            if self._proxy_client is None:
                proxy = self._proxy_url or ""
                _, host, port = _parse_proxy_url(proxy)
                addresses = self._resolve_proxy_host(host, port)
                self._proxy_client = _proxy_http_client(proxy, self._proxy_ca, proxy_addresses=addresses)
            return self._proxy_client

    def _send_once(
        self, method: str, url: str, host: str, timeout: float, json_body: Any, max_bytes: int,
        headers: Mapping[str, str] | None = None, *, use_proxy: bool = False, require_complete: bool = False,
    ) -> tuple[int, httpx.Headers, str]:
        """Send one request, never in parallel with another request to ``host`` or to another tenant of its vendor:
        from another thread using this client, or with a shared gate from another client (spaced across clients)."""
        vendor = self.vendor_for(host)
        keys = sorted({host, *((_VENDOR_KEY + vendor,) if vendor else ())})  # one lock order: no deadlock
        with ExitStack() as stack:
            for key in keys:
                self._lock_host(stack, key)
            return self._send_unlocked(
                method, url, host, timeout, json_body, max_bytes, headers, use_proxy=use_proxy,
                require_complete=require_complete,
            )

    def _send_unlocked(
        self, method: str, url: str, host: str, timeout: float, json_body: Any, max_bytes: int,
        headers: Mapping[str, str] | None = None, *, use_proxy: bool = False, require_complete: bool = False,
    ) -> tuple[int, httpx.Headers, str]:
        self._remaining(timeout)
        vendor = self.vendor_for(host)
        if vendor is not None:
            if self.vendor_budget.is_blocked(vendor):
                raise VendorBlocked(vendor, host)
            if self.vendor_allowance(vendor) == 0:
                raise RequestBudgetExceeded(
                    f"request budget exhausted for vendor {vendor}", scope="vendor", host=host, vendor=vendor,
                )
        if self.block_threshold is not None and self.block_streak(host) >= self.block_threshold:
            raise HostBlocked(host)
        client = self._get_proxy_client() if use_proxy else self._client
        keys = (host, _VENDOR_KEY + vendor) if vendor is not None else (host,)
        if self._gate is not None:
            for key in keys:
                self._gate.space(key, self.host_delay(key), self._clock, self._budget_sleep)
        # The local budgets come first: the request gate may claim a persistent per-source quota, which only an
        # attempt that is actually sent may use.
        with self._counter_lock:
            self._check_budget(host)
            if self._request_gate is not None:
                self._request_gate(url)
            self._charge(host)
            if vendor is not None:
                self._vendor_spent[vendor] = self._vendor_spent.get(vendor, 0) + 1
        if vendor is not None:
            self.vendor_budget.charge(vendor, host=host if self._interactive_budget is not None else None)
        elif self._interactive_budget is not None:
            self._interactive_budget.charge_host(host)
        self._throttle(*keys)
        kwargs: dict[str, Any] = {"timeout": self._remaining(timeout)}
        if not use_proxy:
            kwargs["extensions"] = {PINNED_ADDRESSES: self._validated.get(host, ())}
        if json_body is not None:
            kwargs["json"] = json_body
        if headers:
            kwargs["headers"] = dict(headers)
        try:
            if self._gate is not None:
                self._gate.mark_sent(keys, self._clock())
            with client.stream(method, url, **kwargs) as response:
                status = response.status_code
                blocked = status in (403, 429)
                if blocked:
                    self._adapt_response_delays(host, vendor, status)
                    if self._interactive_budget is not None:
                        retry_after = _retry_after(response, self._wall_clock(), cap=86_400)
                        self._interactive_budget.block_host(host, method, url, status, retry_after)
                if vendor is not None:
                    self.vendor_budget.record(vendor, status)
                body = bytearray()
                exceeded_limit = False
                for chunk in response.iter_bytes():
                    self._remaining(timeout)
                    if require_complete and len(chunk) > max_bytes - len(body):
                        exceeded_limit = True
                        break
                    body.extend(chunk)
                    if not require_complete and len(body) >= max_bytes:
                        del body[max_bytes:]
                        break
                encoding = response.charset_encoding
                headers = response.headers
        except httpx.InvalidURL as exc:  # e.g. a host Python's IDNA codec accepts but httpx (IDNA2008) refuses
            raise URLRejected("invalid_url") from exc
        except httpx.HTTPError as exc:
            raise HttpError(f"request failed: {type(exc).__name__}") from exc
        if not blocked:
            self._adapt_response_delays(host, vendor, status)
        if exceeded_limit:
            raise HttpError("response body exceeds byte limit")
        raw = bytes(body)
        return status, headers, _decode_body(raw, encoding)

    def _resolve(self, host: str, port: int) -> tuple[str, ...]:
        def resolve() -> tuple[str, ...]:
            return resolve_public_addresses(host, port, resolver=self._resolver)

        if self.deadline is None:
            return resolve()
        return run_bounded(
            resolve, slots=_DNS_SLOTS, remaining=lambda: self._remaining(threading.TIMEOUT_MAX),
            timeout_error=lambda: RequestBudgetExceeded("request time budget exhausted while resolving host"),
        )

    def _fetch(
        self, method: str, url: str, timeout: float | None, json_body: Any = None,
        allowed_domains: tuple[str, ...] = (), *, max_bytes: int | None = None,
        headers: Mapping[str, str] | None = None, retry_rate_limited: bool = True,
        follow_redirects: bool = True, require_complete: bool = False, exact_host: str = "",
    ) -> tuple[int, str, str]:
        effective_timeout = self.timeout if timeout is None else timeout
        byte_limit = self.max_bytes if max_bytes is None else max_bytes
        exact_host = normalize_host(exact_host)
        current = url
        first_origin: tuple[str, str, int | None] | None = None
        for _hop in range(MAX_REDIRECTS + 1):
            self._remaining(effective_timeout)
            admitted = admit_url(current, allowed_domains=allowed_domains)
            if self._is_denied(admitted.hostname):
                raise URLRejected("blocked_source")
            request_url, connect_host = _wire_target(admitted.url)
            # Every per-host rule (deny list, budgets, request gate, pinned addresses) applies to the host HTTPX
            # contacts: a host written with a Unicode dot (U+3002) is sent as "linkedin.com", so it is denied too.
            host = normalize_host(connect_host)
            if self._is_denied(host):
                raise URLRejected("blocked_source")
            if (exact_host or self.requires_scoped_host(host)) and host != exact_host:
                raise URLRejected("scoped_host_required")
            if self._interactive_budget is not None:
                self._interactive_budget.check_host(host)
            origin = (request_url.scheme, host, admitted.port)
            if self.require_https and origin[0] != "https":
                raise URLRejected("https_required")
            # Resolve once per hop; the transport connects only to these validated addresses (no second lookup).
            use_proxy = False
            try:
                self._validated[host] = self._resolve(connect_host, admitted.port)
            except URLRejected as exc:
                if not (
                    exc.reason == "dns_resolution_failed" and self._proxy_url
                    and request_url.scheme == "https" and request_url.port in {None, 443}
                    and connect_host in self._proxy_fallback_hosts and method in {"GET", "HEAD"}
                    and json_body is None and not headers
                ):
                    raise
                # Only this explicit fallback delegates DNS and IP filtering to the trusted proxy.
                # A non-public DNS answer is never a fallback condition; redirects restart all checks.
                use_proxy = True
            current = admitted.url
            first_origin = first_origin or origin
            # Request headers (credentials) go only to the origin they were meant for (scheme, host and port), never
            # to a redirect target on another host or downgraded to plain HTTP.
            hop_headers = headers if origin == first_origin else None
            vendor = self.vendor_for(host)
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    status, response_headers, text = self._send_once(
                        method, str(request_url), host, effective_timeout, json_body, byte_limit, hop_headers,
                        use_proxy=use_proxy, require_complete=require_complete,
                    )
                except HttpError as exc:
                    if attempt == MAX_ATTEMPTS or not _is_transient(exc, method):
                        raise
                    self._budget_sleep(0.5 * attempt)
                    continue
                if (status in (403, 429) and self._interactive_budget is not None
                        or vendor is not None and self.vendor_budget.is_blocked(vendor)):
                    break
                if status not in RETRY_STATUSES or attempt == MAX_ATTEMPTS or (status == 429 and not retry_rate_limited):
                    break
                delay = _retry_after(httpx.Response(status, headers=response_headers), self._wall_clock())
                self._budget_sleep(0.5 * attempt if delay is None else delay)
            location = response_headers.get("Location")
            if follow_redirects and status in REDIRECT_STATUSES and location:
                current = urljoin(current, location)
                if status in {301, 302, 303}:
                    method, json_body = "GET", None
                continue
            return status, current, text
        raise HttpError(f"too many redirects (max {MAX_REDIRECTS})")

    def _is_denied(self, host: str) -> bool:
        return any(host == d or host.endswith(f".{d}") for d in self._denied_domains)

    # -- public API ------------------------------------------------------

    def get_text(self, url: str, *, allowed_domains: tuple[str, ...] = (),
                 retry_rate_limited: bool = True) -> tuple[int, str, str]:
        """Return status, URL and text. Set ``retry_rate_limited=False`` to handle a 429 immediately."""
        return self._fetch("GET", url, None, allowed_domains=allowed_domains, retry_rate_limited=retry_rate_limited)

    def request_text(
        self, url: str, timeout: float | None = None, *,
        allowed_domains: tuple[str, ...] = (), follow_redirects: bool = True,
        max_bytes: int | None = None, require_complete: bool = False, exact_host: str = "",
    ) -> str:
        """Fetch text with an optional byte limit and host suffix scope.

        The suffix scope and optional exact host apply to every hop. Disable redirects to raise on a 3xx
        response without visiting its target. Set require_complete to reject an oversized body.
        """
        status, final_url, text = self._fetch(
            "GET", url, timeout, allowed_domains=allowed_domains, follow_redirects=follow_redirects,
            max_bytes=max_bytes, require_complete=require_complete, exact_host=exact_host,
        )
        if status >= 300:
            raise HttpError(f"HTTP {status} for {urlsplit(final_url).netloc}", status_code=status)
        return text

    def request_json(
        self,
        url: str,
        method: str = "GET",
        json_body: Any = None,
        timeout: float | None = None,
        *,
        allowed_domains: tuple[str, ...] = (),
        max_bytes: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict | list:
        """Execute an HTTP request and parse the response body as JSON.

        ``headers`` (for example an API key) are sent to the requested host only, never to a redirect target.
        """
        status, final_url, text = self._fetch(
            method.upper(), url, timeout, json_body, allowed_domains, max_bytes=max_bytes, headers=headers,
        )
        if status >= 300:
            raise HttpError(f"HTTP {status} for {urlsplit(final_url).netloc}", status_code=status)
        try:
            return json.loads(text)
        except ValueError as exc:
            raise HttpError("response was not valid JSON", status_code=status) from exc


__all__ = ["HostGate", "HttpClient", "HttpError", "RequestBudgetExceeded", "URLRejected", "VendorBlocked", "VendorBudget"]
