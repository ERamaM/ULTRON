"""HTTPX transport that connects only to addresses the caller already validated.

``HttpClient`` resolves and validates a hostname once per hop and passes the answer in the request extension
``PINNED_ADDRESSES``. This transport sends the request to those numeric addresses, so the hostname is never resolved
again at connect time. The ``Host`` header and TLS (SNI and certificate hostname verification) keep the original
hostname. Each hostname gets its own connection pool, so a connection authenticated for one hostname is never reused
for another hostname that shares an address.
"""

from __future__ import annotations

import ipaddress
import ssl
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from functools import lru_cache

import httpx

from ultron.infra.http_deadline import DeadlineBackend, set_wire_backend
from ultron.infra.urlpolicy import URLRejected

PINNED_ADDRESSES = "ultron.pinned_addresses"
MAX_PINNED_ATTEMPTS = 3  # bounds connect fallbacks so many unreachable addresses cannot stall a run
MAX_POOLS = 16  # least recently used per-hostname pools beyond this are closed

WireFactory = Callable[[], httpx.BaseTransport]


@lru_cache(maxsize=1)
def _shared_ssl_context() -> ssl.SSLContext:
    """One verified TLS context per process (loading the CA bundle is slow); verification stays required."""
    return httpx.create_ssl_context(verify=True, trust_env=False)


def default_wire() -> httpx.BaseTransport:
    """Create an ``httpx.HTTPTransport`` using system trust without proxy env vars."""
    transport = httpx.HTTPTransport(verify=_shared_ssl_context(), trust_env=False, retries=0)
    set_wire_backend(transport, DeadlineBackend())
    return transport


class _ReleasingStream(httpx.SyncByteStream):
    """A response body that marks its pool idle again once the response is closed."""

    def __init__(self, stream: httpx.SyncByteStream, release: Callable[[], None]) -> None:
        self._stream = stream
        self._release: Callable[[], None] | None = release

    def __iter__(self) -> Iterator[bytes]:
        yield from self._stream

    def close(self) -> None:
        """Close the wrapped body, then release its pool (once)."""
        try:
            self._stream.close()
        finally:
            release, self._release = self._release, None
            if release is not None:
                release()


class PinnedTransport(httpx.BaseTransport):
    """HTTP transport connecting strictly to pre-resolved, SSRF-validated IP addresses.

    Threads may share it: pools are looked up under a lock, and a pool with a response still open is never evicted.
    """
    def __init__(self, wire_factory: WireFactory = default_wire, max_pools: int = MAX_POOLS) -> None:
        self._wire_factory = wire_factory
        self._max_pools = max(1, max_pools)
        self._wires: OrderedDict[str, httpx.BaseTransport] = OrderedDict()
        self._busy: dict[str, int] = {}
        self._lock = threading.Lock()

    def _wire(self, hostname: str) -> httpx.BaseTransport:
        """The pool of ``hostname``, marked busy until its response is closed (see ``_release``)."""
        with self._lock:
            self._busy[hostname] = self._busy.get(hostname, 0) + 1
            wire = self._wires.get(hostname)
            if wire is not None:
                self._wires.move_to_end(hostname)
                return wire
            # Evicting an idle pool is safe and keeps open keep-alive sockets bounded on runs that touch hundreds of
            # hosts; a pool another thread is still reading a response from is skipped.
            idle = [host for host in self._wires if not self._busy.get(host)]
            for host in idle[:max(0, len(self._wires) - self._max_pools + 1)]:
                self._wires.pop(host).close()
            wire = self._wires[hostname] = self._wire_factory()
            return wire

    def _release(self, hostname: str) -> None:
        with self._lock:
            left = self._busy.get(hostname, 0) - 1
            if left > 0:
                self._busy[hostname] = left
            else:
                self._busy.pop(hostname, None)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send ``request`` using its pinned address extension, rejecting unpinned requests."""
        addresses = tuple(request.extensions.get(PINNED_ADDRESSES) or ())
        if not addresses:
            raise URLRejected("unpinned_request")  # fail closed: never let the OS resolve the name here
        hostname = request.url.raw_host.decode("ascii")  # IDNA-encoded, as TLS SNI requires
        wire = self._wire(hostname)
        try:
            response = self._send(wire, request, hostname, addresses)
        except BaseException:
            self._release(hostname)
            raise
        if response.is_closed or not isinstance(response.stream, httpx.SyncByteStream):
            self._release(hostname)  # a body already read in full (in-memory responses) holds nothing open
        else:
            response.stream = _ReleasingStream(response.stream, lambda: self._release(hostname))
        return response

    def _send(self, wire: httpx.BaseTransport, request: httpx.Request, hostname: str,
              addresses: tuple[str, ...]) -> httpx.Response:
        ordered = sorted(addresses, key=lambda value: ipaddress.ip_address(value).version)[:MAX_PINNED_ATTEMPTS]
        for index, address in enumerate(ordered):
            headers = request.headers.copy()
            headers["Host"] = request.headers.get("Host") or request.url.netloc.decode("ascii")
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=headers,
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": hostname},
            )
            try:
                return wire.handle_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(ordered) - 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def close(self) -> None:
        """Close all cached origin transport pools."""
        with self._lock:
            wires, self._wires = self._wires, OrderedDict()
        for wire in wires.values():
            wire.close()


__all__ = ["MAX_PINNED_ATTEMPTS", "MAX_POOLS", "PINNED_ADDRESSES", "PinnedTransport", "default_wire"]
