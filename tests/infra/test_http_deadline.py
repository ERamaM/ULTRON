import socket
import ssl
from collections import deque
from types import SimpleNamespace

import httpcore
import httpx
import pytest

from ultron.infra.http_deadline import DeadlineBackend, wire_deadline
from ultron.infra.http_errors import HostBlocked
from ultron.infra.net import HttpClient, HttpError, RequestBudgetExceeded
from ultron.infra.vendor_budget import VendorBudget

HTTP_URL = "http://jobs.example.org/"
HTTPS_URL = "https://jobs.example.org/"
ORIGIN_IP = "93.184.216.34"
PROXY_IP = "10.0.0.10"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class ScriptedSocket:
    """Supply normal wire responses on a controlled clock, with no socket or worker thread."""

    def __init__(self, clock, reads=(), *, send_time=0.0, send_size=None, write_error=None):
        self.clock = clock
        self.chunks = deque(reads)
        self.send_time = send_time
        self.send_size = send_size
        self.write_error = write_error
        self.timeout = None
        self.read_timeouts = []
        self.write_timeouts = []
        self.closed = False
        self.sent = bytearray()

    def setsockopt(self, *args):
        pass

    def settimeout(self, timeout):
        self.timeout = timeout

    def _wait(self, seconds):
        if self.timeout is not None and seconds > self.timeout:
            self.clock.now += self.timeout
            raise TimeoutError("operation timed out")
        self.clock.now += seconds

    def recv(self, size):
        self.read_timeouts.append(self.timeout)
        seconds, data = self.chunks.popleft()
        self._wait(seconds)
        return data

    def send(self, data):
        self.write_timeouts.append(self.timeout)
        self._wait(self.send_time)
        if self.write_error is not None:
            raise self.write_error
        size = len(data) if self.send_size is None else self.send_size
        self.sent.extend(data[:size])
        return size

    def close(self):
        self.closed = True


def _client(clock, **options):
    resolve = options.pop("resolver", lambda *_: [ORIGIN_IP])
    return HttpClient(
        max_requests=10, max_requests_per_host=10, min_interval_per_host=0.0,
        resolver=resolve, sleep=lambda _: None, clock=clock, timeout=1.0, **options,
    )


def _patch_connection(monkeypatch, wire):
    connects = []

    def dial(address, timeout, *, source_address):
        connects.append((address, timeout))
        return wire

    monkeypatch.setattr(socket, "create_connection", dial)
    monkeypatch.setattr("httpcore._backends.sync.is_socket_readable", lambda _: False)
    return connects


@pytest.mark.parametrize("reads", [
    [(0.8, b"HTTP/1.1 200 OK\r\n"), (0.8, b"Content-Length: 2\r\n"), (0.8, b"Connection: close\r\n"),
     (0.8, b"\r\nok")],
    [(0.8, b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n"), (0.8, b"a"), (0.8, b"b"), (0.8, b"cd")],
])
def test_response_reads_take_only_the_time_left_in_the_wire_attempt(monkeypatch, reads):
    clock = Clock()
    wire = ScriptedSocket(clock, reads)
    connects = _patch_connection(monkeypatch, wire)
    with _client(clock) as client, pytest.raises(HttpError, match="longer than the request timeout"):
        client.get_text(HTTP_URL)
    assert wire.read_timeouts == pytest.approx([1.0, 1.0, 1.0, 0.6])
    assert clock() == pytest.approx(3.0)
    assert wire.closed
    assert connects == [((ORIGIN_IP, 80), 1.0)]


def test_run_deadline_and_timeout_are_fresh_on_reused_connection(monkeypatch):
    clock = Clock()
    wire = ScriptedSocket(clock, [(0.8, OK), (0.8, b"HTTP/1.1 200 OK\r\n"), (0.8, b"Content-Length: 2\r\n\r\nok")])
    connects = _patch_connection(monkeypatch, wire)
    with _client(clock, deadline=2.0) as client:
        assert client.get_text(HTTP_URL)[-1] == "ok"
        with pytest.raises(RequestBudgetExceeded, match="request time budget exhausted"):
            client.get_text(HTTP_URL)
    assert wire.read_timeouts == pytest.approx([1.0, 1.0, 0.4])
    assert clock() == pytest.approx(2.0)
    assert wire.closed
    assert connects == [((ORIGIN_IP, 80), 1.0)]


def test_request_writes_recalculate_after_partial_sends(monkeypatch):
    clock = Clock()
    wire = ScriptedSocket(clock, send_time=0.8, send_size=1)
    _patch_connection(monkeypatch, wire)
    with _client(clock) as client, pytest.raises(HttpError, match="longer than the request timeout"):
        client.get_text(HTTP_URL)
    assert wire.write_timeouts == pytest.approx([1.0, 1.0, 1.0, 0.6])
    assert wire.read_timeouts == []
    assert clock() == pytest.approx(3.0)
    assert wire.closed


@pytest.mark.parametrize(("error", "mapped"), [(BrokenPipeError(), httpcore.WriteError), (TimeoutError(), httpcore.WriteTimeout)])
def test_socket_write_keeps_httpcore_error_types(monkeypatch, error, mapped):
    wire = ScriptedSocket(Clock(), write_error=error)
    _patch_connection(monkeypatch, wire)
    stream = DeadlineBackend().connect_tcp(ORIGIN_IP, 80)
    with pytest.raises(mapped):
        stream.write(b"request", timeout=1.0)
    stream.close()


def test_connect_fallback_and_native_tls_share_one_run_deadline(monkeypatch):
    clock = Clock()
    wire = ScriptedSocket(clock)
    connects = []
    tls_calls = []
    next_ip = "93.184.216.35"

    def dial(address, timeout, *, source_address):
        connects.append((address, timeout))
        if address[0] == ORIGIN_IP:
            clock.now += 0.9
            raise OSError("address unavailable")
        clock.now += 0.4
        return wire

    def wrap_socket(context, sock, *, server_hostname):
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        tls_calls.append((server_hostname, sock.timeout))
        sock._wait(0.7)

    monkeypatch.setattr(socket, "create_connection", dial)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap_socket)
    with (
        _client(clock, deadline=1.7, resolver=lambda *_: [ORIGIN_IP, next_ip]) as client,
        pytest.raises(RequestBudgetExceeded, match="request time budget exhausted"),
    ):
        client.get_text(HTTPS_URL)
    assert [address for address, _ in connects] == [(ORIGIN_IP, 443), (next_ip, 443)]
    assert [timeout for _, timeout in connects] == pytest.approx([1.0, 0.8])
    assert [host for host, _ in tls_calls] == ["jobs.example.org"]
    assert [timeout for _, timeout in tls_calls] == pytest.approx([0.4])
    assert wire.closed


def test_deadline_is_reset_for_later_connects(monkeypatch):
    clock = Clock()
    wire = ScriptedSocket(clock)
    calls = _patch_connection(monkeypatch, wire)
    backend = DeadlineBackend()
    with wire_deadline(clock, 1.0):
        with wire_deadline(clock, 0.0), pytest.raises(httpcore.ConnectTimeout):
            backend.connect_tcp(ORIGIN_IP, 80)
        backend.connect_tcp(ORIGIN_IP, 80).close()
    backend.connect_tcp(ORIGIN_IP, 80).close()
    assert calls == [((ORIGIN_IP, 80), 1.0), ((ORIGIN_IP, 80), None)]


@pytest.mark.parametrize("finish_handshake", [False, True])
def test_https_proxy_bounds_outer_io_in_stock_nested_tls(monkeypatch, finish_handshake):
    clock = Clock()
    connected = b"HTTP/1.1 200 Connection established\r\n\r\n"
    proxy = ScriptedSocket(clock, [(0.8, connected), (0.8, b"record"), (0.8, b"record"), (0.8, b"record")])
    connects = _patch_connection(monkeypatch, proxy)
    proxy_names = []
    origin_names = []

    def wrap_socket(context, sock, *, server_hostname):
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        proxy_names.append(server_hostname)
        return sock

    def wrap_bio(context, *, incoming, outgoing, server_hostname):
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        origin_names.append(server_hostname)

        def wants_record(*args):
            outgoing.write(b"tls")
            raise ssl.SSLWantReadError(ssl.SSL_ERROR_WANT_READ, "waiting for next TLS record")

        return SimpleNamespace(
            do_handshake=(lambda: None) if finish_handshake else wants_record,
            selected_alpn_protocol=lambda: "http/1.1", read=wants_record,
            write=lambda data: len(data),
        )

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap_socket)
    monkeypatch.setattr(ssl.SSLContext, "wrap_bio", wrap_bio)

    with _client(
        clock, proxy_url="https://proxy.example.org", proxy_resolver=lambda *_: [PROXY_IP],
        proxy_fallback_hosts=["jobs.example.org"], resolver=lambda *_: (),
    ) as client, pytest.raises(HttpError, match="longer than the request timeout"):
        client.get_text(HTTPS_URL)
    assert proxy_names == ["proxy.example.org"]
    assert origin_names == ["jobs.example.org"]
    assert proxy.read_timeouts == pytest.approx([1.0, 1.0, 1.0, 0.6])
    assert b"CONNECT jobs.example.org:443 HTTP/1.1" in proxy.sent
    assert clock() == pytest.approx(3.0)
    assert proxy.closed
    assert connects == [((PROXY_IP, 443), 1.0)]


def test_injected_transport_can_only_be_checked_when_it_returns():
    clock = Clock()

    def handle(request):
        clock.now += 4.0
        return httpx.Response(200, content=b"ok")

    with (
        _client(clock, transport=httpx.MockTransport(handle)) as client,
        pytest.raises(HttpError, match="longer than the request timeout"),
    ):
        client.get_text(HTTP_URL)
    assert clock() == pytest.approx(4.0)


@pytest.mark.parametrize("status", [403, 429])
def test_late_blocked_response_still_quarantines_host_and_records_vendor(status):
    clock = Clock()
    budget = VendorBudget(max_requests=10, strict_source_quarantine=True)
    calls = []

    def handle(request):
        calls.append(request)
        clock.now += 4.0
        return httpx.Response(status, content=b"blocked")

    with _client(
        clock, transport=httpx.MockTransport(handle), vendor_budget=budget, vendor_of=lambda _: "test-vendor",
    ) as client:
        assert client.get_text(HTTPS_URL) == (status, HTTPS_URL, "")
        with pytest.raises(HostBlocked):
            client.get_text(HTTPS_URL)
    assert budget.host_blocks["jobs.example.org"]["status"] == status
    assert budget.strikes("test-vendor") == 1
    assert len(calls) == 1
