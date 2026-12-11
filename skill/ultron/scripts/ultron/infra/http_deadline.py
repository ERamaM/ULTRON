"""Carry one HTTP attempt deadline across ULTRON's synchronous TCP and TLS operations.

DNS resolution and externally supplied transports have their own timeout contracts.
"""

from __future__ import annotations

import socket
import ssl
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import httpcore
import httpx
from httpcore._backends.sync import TLSinTLSStream

_ATTEMPT: ContextVar[tuple[Callable[[], float], float] | None] = ContextVar("http_attempt", default=None)


@contextmanager
def wire_deadline(clock: Callable[[], float], stop: float) -> Iterator[None]:
    """Apply a deadline to wire I/O in this attempt, including on reused connections."""
    token = _ATTEMPT.set((clock, stop))
    try:
        yield
    finally:
        _ATTEMPT.reset(token)


def _timeout(maximum: float | None, error: type[Exception]) -> float | None:
    attempt = _ATTEMPT.get()
    if attempt is None:
        return maximum
    clock, stop = attempt
    remaining = stop - clock()
    if remaining <= 0:
        raise error("HTTP attempt deadline expired")
    return remaining if maximum is None else min(remaining, maximum)


def _send_all(sock: socket.socket, buffer: bytes, timeout: float | None) -> None:
    remaining = memoryview(buffer)
    while remaining:
        sock.settimeout(_timeout(timeout, TimeoutError))
        sent = sock.send(remaining)
        if sent == 0:
            raise OSError("socket closed during write")
        remaining = remaining[sent:]


class _DeadlineSocket:
    """Supply httpcore's nested TLS loop with an outer socket bounded on each I/O."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._timeout: float | None = None

    def settimeout(self, timeout: float | None) -> None:
        self._timeout = timeout

    def recv(self, size: int) -> bytes:
        self._sock.settimeout(_timeout(self._timeout, TimeoutError))
        return self._sock.recv(size)

    def sendall(self, buffer: bytes) -> None:
        _send_all(self._sock, buffer, self._timeout)

    def close(self) -> None:
        self._sock.close()

    def fileno(self) -> int:
        return self._sock.fileno()

    def getsockname(self) -> Any:
        return self._sock.getsockname()

    def getpeername(self) -> Any:
        return self._sock.getpeername()


class _DeadlineStream(httpcore.NetworkStream):
    def __init__(self, stream: httpcore.NetworkStream, *, tls: bool = False) -> None:
        self._stream = stream
        self._tls = tls

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._stream.read(max_bytes, timeout=_timeout(timeout, httpcore.ReadTimeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        # The stock SyncStream resets an inactivity timeout on every partial send.
        sock = self._stream.get_extra_info("socket")
        try:
            _send_all(sock, buffer, timeout)
        except TimeoutError as exc:
            raise httpcore.WriteTimeout(str(exc)) from exc
        except OSError as exc:
            raise httpcore.WriteError(str(exc)) from exc

    def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        try:
            if self._tls:
                # The stock MemoryBIO loop keeps the original context and SNI. Its outer
                # TLS socket needs a fresh timeout for each record, including at handshake.
                return TLSinTLSStream(_DeadlineSocket(self._stream.get_extra_info("socket")),
                                      ssl_context, server_hostname, timeout)
            timeout = _timeout(timeout, httpcore.ConnectTimeout)
            return _DeadlineStream(self._stream.start_tls(ssl_context, server_hostname, timeout), tls=True)
        except TimeoutError as exc:
            self.close()
            raise httpcore.ConnectTimeout(str(exc)) from exc
        except OSError as exc:
            self.close()
            raise httpcore.ConnectError(str(exc)) from exc
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._stream.close()

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class DeadlineBackend(httpcore.SyncBackend):
    """Use the attempt's remaining time for each stock synchronous connection and stream operation."""

    def connect_tcp(
        self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        """Connect to the given address and wrap its stream for deadline-aware I/O."""
        stream = super().connect_tcp(
            host, port, timeout=_timeout(timeout, httpcore.ConnectTimeout),
            local_address=local_address, socket_options=socket_options,
        )
        return _DeadlineStream(stream)


def set_wire_backend(transport: httpx.HTTPTransport, backend: DeadlineBackend) -> None:
    """Install a synchronous backend before the HTTPX transport opens its first connection."""
    # HTTPX does not expose httpcore's network_backend argument.
    transport._pool._network_backend = backend
