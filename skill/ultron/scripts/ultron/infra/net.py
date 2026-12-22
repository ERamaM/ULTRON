"""Safe HTTP client: SSRF checks on every hop, request budgets, throttling, retries, size cap."""

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from concurrent.futures import Future, wait
from contextlib import ExitStack
from datetime import UTC
from email.utils import parsedate_to_datetime
from functools import lru_cache
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from ultron import __version__
from ultron.infra.host_gate import HostGate, normalize_host
from ultron.infra.host_quarantine import HostAttempt, HostQuarantine
from ultron.infra.http_body import ACCEPT_ENCODING, BoundedBodyDecoder, is_pdf_response, require_text
from ultron.infra.http_deadline import DeadlineBackend, set_wire_backend, wire_deadline
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded, SourceChallenge, VendorBlocked
from ultron.infra.pinned_transport import MAX_PINNED_ATTEMPTS, PINNED_ADDRESSES, PinnedTransport
from ultron.infra.urlpolicy import (
    Resolver,
    URLRejected,
    admit_url,
    blocked_source_domains,
    domain_is_denied,
    resolve_public_addresses,
)

if TYPE_CHECKING:
    from ultron.infra.vendor_budget import VendorBudget

USER_AGENT = f"ULTRON/{__version__}"
MAX_REDIRECTS = 5
MAX_ATTEMPTS = 3
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 10.0
# Adaptive per-host delay: a 429 doubles it (at least 5s, at most 15s); each 2xx lowers it by 0.5s.
HOST_BACKOFF_MIN = 5.0
HOST_BACKOFF_MAX = 15.0
HOST_BACKOFF_DECAY = 0.5
ATTEMPT_TIME_FACTOR = 3  # wall-clock allowance for one attempt, in multiples of its timeout
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_DNS_SLOTS = threading.BoundedSemaphore(16)

@lru_cache(maxsize=4)
def _proxy_tls_context(cafile: str | None) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=cafile) if cafile else httpx.create_ssl_context(trust_env=False)


class _PinnedProxyBackend(DeadlineBackend):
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
            set_wire_backend(transport, _PinnedProxyBackend(host, proxy_addresses))
        return httpx.Client(
            transport=transport, trust_env=False, follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": ACCEPT_ENCODING},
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


def _is_transient(exc: HttpError, method: str) -> bool:
    """Connect failures never reached the server, so any method may retry; read timeouts only for safe methods."""
    cause = exc.__cause__
    if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    return isinstance(cause, httpx.ReadTimeout) and method in {"GET", "HEAD"}


def _body_source(response: httpx.Response) -> tuple[BoundedBodyDecoder, Iterable[bytes]]:
    """Raw body chunks and the decoder that bounds their decompressed size.

    A response built from in-memory bytes (a mock transport) was already read and decoded by httpx, so its content
    is passed through as is; a network response is read raw and decoded here under the byte cap.
    """
    if response.is_stream_consumed:
        return BoundedBodyDecoder("identity"), (response.content,)
    return BoundedBodyDecoder(response.headers.get("content-encoding", "")), response.iter_raw()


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
        prior_requests_by_host: Mapping[str, int] | None = None,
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
        request_reserve: int = 0,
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
        host_quarantine: HostQuarantine | None = None,
        challenge_detector: Callable[[str], bool] | None = None,
    ) -> None:
        # With a threshold, a host whose consecutive 403/429 streak reached it gets no more requests from this
        # client: no retry, no redirect hop and no fallback call to it (they raise HostBlocked instead).
        self.block_threshold = block_threshold
        # Additional denials supplement the bundled source policy on every hop, including optional clients.
        self._denied_domains = (*blocked_source_domains(), *denied_domains)
        # Called with the URL before every attempt (each retry and redirect hop included), right before it is sent:
        # it may raise to refuse the attempt (per-source request limits kept outside this module).
        self._request_gate = request_gate
        self._host_quarantine = host_quarantine
        self._challenge_detector = challenge_detector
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
        # A continuation shares the original host limits but reports only its own traffic.
        self._prior_host_requests = dict(prior_requests_by_host or {})
        self._per_host: dict[str, int] = {}
        self._last_request: dict[str, float] = {}
        self._host_delay: dict[str, float] = {}
        self._block_streak: dict[str, int] = {}
        # Preserve the responding host even when a redirect or later fallback hides its denial.
        self.denied_hosts: set[str] = set()
        self._validated: dict[str, tuple[str, ...]] = {}  # hostname -> addresses validated for the current hop
        # Vendor level (``vendor_of`` maps a host to its ATS vendor, or None): the run-wide ``vendor_budget`` caps and
        # blocks every tenant host of a vendor together; this client stops at ``vendor_share`` of the run's cap.
        # Requests to hosts of one vendor are also spaced by the vendor's interval, whichever tenant they go to.
        self._vendor_of = vendor_of
        self.vendor_budget = vendor_budget
        self.request_reserve = max(0, request_reserve)
        self.vendor_share = vendor_share
        # With ``vendor_base`` (the run's spend per vendor when this client was built), ``vendor_share`` counts from
        # that spend instead of from zero, never past ``vendor_limit`` of the cap.
        self._vendor_base = dict(vendor_base) if vendor_base is not None else None
        self.vendor_limit = vendor_limit
        self._host_budget = (
            vendor_budget if vendor_budget is not None and vendor_budget.tracks_hosts else None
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
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": ACCEPT_ENCODING},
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
            raise RequestBudgetExceeded("request time budget exhausted", timed_out=True)
        return min(remaining, maximum)

    def _check_attempt_time(self, stop: float) -> None:
        self._remaining(threading.TIMEOUT_MAX)
        if self._clock() >= stop:
            raise HttpError("HTTP attempt took longer than the request timeout")

    def wait(self, seconds: float) -> None:
        """Sleep ``seconds`` with this client's sleep function (tests replace it), e.g. until a vendor pause ends."""
        self._sleep(seconds)

    def _budget_sleep(self, seconds: float) -> None:
        if self._remaining(seconds) < seconds:
            raise RequestBudgetExceeded("request time budget exhausted during retry or throttling", timed_out=True)
        self._sleep(seconds)

    def _lock_host(self, stack: ExitStack, key: str) -> None:
        lock = self._host_policies.lock_for(key)
        if self.deadline is None:
            stack.enter_context(lock)
        elif lock.acquire(timeout=self._remaining(threading.TIMEOUT_MAX)):
            stack.callback(lock.release)
        else:
            raise RequestBudgetExceeded("request time budget exhausted while waiting for the host", timed_out=True)

    def _check_budget(self, host: str) -> None:
        """Refuse an attempt the client or shared host budget disallows."""
        if self.requests_made >= self.max_requests:
            raise RequestBudgetExceeded(f"global request budget of {self.max_requests} exhausted", scope="global")
        spent = self._per_host.get(host, 0) + self._prior_host_requests.get(host, 0)
        if spent >= self.max_requests_per_host:
            raise RequestBudgetExceeded(f"request budget of {self.max_requests_per_host} exhausted for {host}", scope="host", host=host)
        if self._host_budget is not None:
            self._host_budget.check_host(host)

    def _charge(self, host: str) -> None:
        self.requests_made += 1
        self._per_host[host] = self._per_host.get(host, 0) + 1

    @property
    def strict_source_quarantine(self) -> bool:
        """Whether an access denial or a confirmed challenge quarantines the exact host for this run."""
        return self.vendor_budget is not None and self.vendor_budget.strict_source_quarantine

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
            timeout_error=lambda: RequestBudgetExceeded("request time budget exhausted while resolving proxy host", timed_out=True),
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
    ) -> tuple[int, httpx.Headers, str | bytes]:
        """Send one request, never in parallel with another request to ``host`` or to another tenant of its vendor:
        from another thread using this client, or with a shared gate from another client (spaced across clients)."""
        vendor = self.vendor_for(host)
        keys = sorted({host, *((_VENDOR_KEY + vendor,) if vendor else ())})  # one lock order: no deadlock
        with ExitStack() as stack:
            for key in keys:
                self._lock_host(stack, key)
            # The gate serializes sends to both keys. Check before claiming any persistent source allowance.
            if self.request_reserve and self.vendor_budget is not None:
                self.vendor_budget.check_reserve(host, vendor, self.request_reserve)
            attempt = stack.enter_context(self._host_quarantine.reserve(host)) if self._host_quarantine else None
            result = self._send_unlocked(
                method, url, host, timeout, json_body, max_bytes, headers, use_proxy=use_proxy,
                require_complete=require_complete, attempt=attempt,
            )
            if attempt is not None:
                attempt.permitted = result[0] not in (403, 429)
            return result

    def _send_unlocked(
        self, method: str, url: str, host: str, timeout: float, json_body: Any, max_bytes: int,
        headers: Mapping[str, str] | None = None, *, use_proxy: bool = False, require_complete: bool = False,
        attempt: HostAttempt | None = None,
    ) -> tuple[int, httpx.Headers, str | bytes]:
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
            self.vendor_budget.charge(vendor, host=host if self._host_budget is not None else None)
        elif self._host_budget is not None:
            self._host_budget.charge_host(host)
        self._throttle(*keys)
        kwargs: dict[str, Any] = {"timeout": self._remaining(timeout)}
        if not use_proxy:
            kwargs["extensions"] = {PINNED_ADDRESSES: self._validated.get(host, ())}
        if json_body is not None:
            kwargs["json"] = json_body
        if headers:
            kwargs["headers"] = dict(headers)
        attempt_stop = self._clock() + timeout * ATTEMPT_TIME_FACTOR
        wire_stop = min(attempt_stop, self.deadline) if self.deadline is not None else attempt_stop
        response_started = False
        try:
            if self._gate is not None:
                self._gate.mark_sent(keys, self._clock())
            if attempt is not None:
                attempt.dispatched = True
            with wire_deadline(self._clock, wire_stop), client.stream(method, url, **kwargs) as response:
                response_started = True
                status = response.status_code
                blocked = status in (403, 429)
                detector = self._challenge_detector if status == 200 and self.strict_source_quarantine else None
                if blocked:
                    self.denied_hosts.add(host)
                    self._adapt_response_delays(host, vendor, status)
                    if self._host_budget is not None:
                        retry_after = _retry_after(response, self._wall_clock(), cap=86_400)
                        self._host_budget.block_host(host, method, url, status, retry_after)
                if vendor is not None and detector is None:
                    self.vendor_budget.record(vendor, status)
                if blocked and self.strict_source_quarantine:
                    return status, response.headers, ""
                self._check_attempt_time(attempt_stop)
                body = bytearray()
                exceeded_limit = False
                decoder, raw_chunks = _body_source(response)
                for raw_chunk in raw_chunks:
                    self._check_attempt_time(attempt_stop)
                    chunk, over = decoder.decode(raw_chunk, max_bytes - len(body))
                    if require_complete and over:
                        exceeded_limit = True
                        break
                    body.extend(chunk)
                    if not require_complete and (over or len(body) >= max_bytes):
                        break
                self._check_attempt_time(attempt_stop)
                encoding = response.charset_encoding
                headers = response.headers
        except httpx.InvalidURL as exc:  # e.g. a host Python's IDNA codec accepts but httpx (IDNA2008) refuses
            if attempt is not None and not response_started:
                attempt.dispatched = False
            raise URLRejected("invalid_url") from exc
        except httpx.HTTPError as exc:
            if attempt is not None and not response_started and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                attempt.dispatched = False
            if isinstance(exc, httpx.TimeoutException):
                self._check_attempt_time(attempt_stop)
            raise HttpError(f"request failed: {type(exc).__name__}") from exc
        raw = bytes(body)
        document = is_pdf_response(raw, headers.get("Content-Type", ""))
        text = "" if exceeded_limit or (document and detector is None) else _decode_body(raw, encoding)
        if detector is not None and not exceeded_limit:
            # This still holds the exact-host lock. No other request can pass the shared budget first.
            if detector(text):
                self.denied_hosts.add(host)
                self._host_budget.block_host(host, method, url, status, None)
                raise SourceChallenge(host)
            if vendor is not None:
                self.vendor_budget.record(vendor, status)
        if not blocked:
            self._adapt_response_delays(host, vendor, status)
        if exceeded_limit:
            raise HttpError("response body exceeds byte limit")
        return status, headers, raw if document else text

    def _resolve(self, host: str, port: int) -> tuple[str, ...]:
        def resolve() -> tuple[str, ...]:
            return resolve_public_addresses(host, port, resolver=self._resolver)

        if self.deadline is None:
            return resolve()
        return run_bounded(
            resolve, slots=_DNS_SLOTS, remaining=lambda: self._remaining(threading.TIMEOUT_MAX),
            timeout_error=lambda: RequestBudgetExceeded("request time budget exhausted while resolving host", timed_out=True),
        )

    def _fetch(
        self, method: str, url: str, timeout: float | None, json_body: Any = None,
        allowed_domains: tuple[str, ...] = (), *, max_bytes: int | None = None,
        headers: Mapping[str, str] | None = None, retry_rate_limited: bool = True,
        follow_redirects: bool = True, require_complete: bool = False, exact_host: str = "",
    ) -> tuple[int, str, str | bytes]:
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
            if self._host_budget is not None:
                self._host_budget.check_host(host)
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
                if (status in (403, 429) and self._host_budget is not None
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
        return domain_is_denied(host, self._denied_domains)

    # -- public API ------------------------------------------------------

    def get_text(self, url: str, *, allowed_domains: tuple[str, ...] = (),
                 retry_rate_limited: bool = True, follow_redirects: bool = True) -> tuple[int, str, str]:
        """Return status, URL and text, optionally stopping at the first redirect or rate limit."""
        status, final_url, body = self._fetch(
            "GET", url, None, allowed_domains=allowed_domains, retry_rate_limited=retry_rate_limited,
            follow_redirects=follow_redirects,
        )
        return status, final_url, require_text(body, status)

    def request_pdf(self, url: str, *, max_bytes: int) -> bytes:
        """Read a complete bounded PDF at this exact URL without following redirects or retrying rate limits."""
        if max_bytes <= 0:
            raise ValueError("A positive PDF byte limit is required")
        status, _, data = self._fetch(
            "GET", url, None, follow_redirects=False, retry_rate_limited=False,
            max_bytes=min(max_bytes, self.max_bytes), require_complete=True,
        )
        if status != 200:
            raise HttpError(f"HTTP {status} reading PDF", status_code=status)
        if not isinstance(data, bytes) or not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
            raise HttpError("Expected a complete PDF", status_code=status)
        return data

    def request_text(
        self, url: str, timeout: float | None = None, *,
        allowed_domains: tuple[str, ...] = (), follow_redirects: bool = True,
        max_bytes: int | None = None, require_complete: bool = False, exact_host: str = "",
        retry_rate_limited: bool = True,
    ) -> str:
        """Fetch text with an optional byte limit and host suffix scope.

        The suffix scope and optional exact host apply to every hop. Disable redirects to raise on a 3xx
        response without visiting its target. Set require_complete to reject an oversized body.
        Set retry_rate_limited to False to handle a 429 immediately.
        """
        status, final_url, text = self._fetch(
            "GET", url, timeout, allowed_domains=allowed_domains, follow_redirects=follow_redirects,
            max_bytes=max_bytes, require_complete=require_complete, exact_host=exact_host,
            retry_rate_limited=retry_rate_limited,
        )
        if status >= 300:
            raise HttpError(f"HTTP {status} for {urlsplit(final_url).netloc}", status_code=status)
        return require_text(text, status)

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
            return json.loads(require_text(text, status))
        except ValueError as exc:
            raise HttpError("response was not valid JSON", status_code=status) from exc


__all__ = ["HostGate", "HttpClient", "HttpError", "RequestBudgetExceeded", "URLRejected", "VendorBlocked"]
