"""The opt-in ATS proxy is limited to fixed public origins, DNS failures, and bounded proxy DNS."""

from __future__ import annotations

import ssl
import time

import httpcore
import httpx
import pytest

from ultron.core import presets
from ultron.core.ats.registry import GREENHOUSE_BOARD_HOSTS, PROXY_ATS_HOSTS
from ultron.infra import net
from ultron.stages.http_factory import client_for_run

ASHBY = "https://api.ashbyhq.com/posting-api/job-board/example"


def _failed_dns(host: str, port: int) -> tuple[str, ...]:
    raise OSError("no local DNS")


def _resolved_proxy(host: str, port: int) -> tuple[str, ...]:
    return ("10.0.0.10",)


def _run_client(resolver=_failed_dns, proxy_resolver=_resolved_proxy, **kwargs) -> net.HttpClient:
    return client_for_run(
        {"settings": presets.resolve("fast")},
        min_interval_per_host=0,
        min_interval_per_vendor=0,
        resolver=resolver,
        proxy_resolver=proxy_resolver,
        **kwargs,
    )


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "http://proxy.example:8080")
    requests = []

    def make_client(proxy, cafile, *, proxy_addresses=None):
        assert proxy_addresses == ("10.0.0.10",)

        def send(request):
            requests.append(request)
            return httpx.Response(200, json={"jobs": []})

        return httpx.Client(transport=httpx.MockTransport(send), follow_redirects=False)

    monkeypatch.setattr(net, "_proxy_http_client", make_client)
    return requests


def test_opt_in_proxy_on_dns_failure_charges_the_original_host(proxy):
    with _run_client() as client:
        assert client.request_json(ASHBY) == {"jobs": []}
        assert client.requests_by_host() == {"api.ashbyhq.com": 1}
    (request,) = proxy
    assert str(request.url) == ASHBY
    assert request.method == "GET"


def test_standard_environment_proxy_alone_does_not_opt_in(proxy, monkeypatch):
    monkeypatch.delenv("ULTRON_ATS_HTTPS_PROXY")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    with _run_client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(ASHBY)
    assert not proxy


@pytest.mark.parametrize("url", [
    "https://api.ashbyhq.com.example.org/",
    "https://tenant.api.ashbyhq.com/",
    "https://api.ashbyhq.com./",
    "http://api.ashbyhq.com/",
    "https://api.ashbyhq.com:80/",
    "https://api.ashbyhq.com:0/",
])
def test_proxy_only_accepts_exact_https_origins(proxy, url):
    with _run_client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(url)
    assert not proxy


def test_non_public_dns_answer_does_not_enable_the_proxy(proxy):
    with _run_client(lambda host, port: ("127.0.0.1",)) as client, pytest.raises(
        net.URLRejected, match="non_public_address",
    ):
        client.get_text(ASHBY)
    assert not proxy


@pytest.mark.parametrize("kwargs", [{"method": "POST"}, {"headers": {"Authorization": "test-token"}}])
def test_proxy_does_not_forward_mutations_or_caller_headers(proxy, kwargs):
    with _run_client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.request_json(ASHBY, **kwargs)
    assert not proxy


def test_proxy_redirect_reenters_url_validation(monkeypatch, proxy):
    def send(request):
        proxy.append(request)
        return httpx.Response(302, headers={"Location": "https://localhost/"})

    monkeypatch.setattr(
        net, "_proxy_http_client", lambda *a, **k: httpx.Client(transport=httpx.MockTransport(send)),
    )
    with _run_client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(ASHBY)
    assert len(proxy) == 1


def test_proxy_keeps_certificate_and_hostname_verification():
    context = net._proxy_tls_context(None)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_invalid_proxy_url_error_does_not_include_credentials():
    with pytest.raises(net.HttpError, match=r"^invalid proxy URL or CA file$") as exc:
        net._proxy_http_client("socks5://user:secret@proxy.example:8080", None)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_proxy_client_pins_resolved_addresses_for_supported_schemes(scheme):
    with net._proxy_http_client(
        f"{scheme}://proxy.example:8080", None, proxy_addresses=("10.0.0.10",),
    ) as client:
        assert not client.follow_redirects
        backend = client._transport._pool._network_backend
        assert isinstance(backend, net._PinnedProxyBackend)
        assert backend._proxy_host == "proxy.example"
        assert backend._addresses == ("10.0.0.10",)


def test_pinned_proxy_backend_dials_resolved_ip_without_second_lookup(monkeypatch):
    dialed = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        dialed.append((host, port))
        return object()

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect)
    backend = net._PinnedProxyBackend("proxy.example", ("10.0.0.10",))
    backend.connect_tcp("proxy.example", 8080)
    assert dialed == [("10.0.0.10", 8080)]


@pytest.mark.parametrize("error", [httpcore.ConnectError("refused"), httpcore.ConnectTimeout("timed out")])
def test_pinned_proxy_backend_falls_back_on_connect_error_or_timeout(monkeypatch, error):
    dialed = []

    def fake_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        dialed.append((host, port))
        if host == "10.0.0.10":
            raise error
        return "connected"

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect)
    backend = net._PinnedProxyBackend("proxy.example", ("10.0.0.10", "10.0.0.11"))
    assert backend.connect_tcp("proxy.example", 8080) == "connected"
    assert dialed == [("10.0.0.10", 8080), ("10.0.0.11", 8080)]


def test_proxy_dns_lookup_is_bounded_by_request_deadline(monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "http://slow-proxy.example:8080")

    def slow_proxy_dns(host: str, port: int) -> tuple[str, ...]:
        time.sleep(0.5)
        return ("10.0.0.10",)

    start = time.monotonic()
    with (
        _run_client(proxy_resolver=slow_proxy_dns, deadline=start + 0.15) as client,
        pytest.raises(net.RequestBudgetExceeded, match="resolving proxy host"),
    ):
        client.get_text(ASHBY)
    elapsed = time.monotonic() - start
    assert elapsed < 0.4


def test_public_dns_answer_still_uses_pinned_transport(proxy, monkeypatch):
    def send(request):
        assert request.extensions[net.PINNED_ADDRESSES] == ("93.184.216.34",)
        return httpx.Response(200, text="direct")

    monkeypatch.setattr(net, "PinnedTransport", lambda: httpx.MockTransport(send))
    with _run_client(lambda host, port: ("93.184.216.34",)) as client:
        assert client.get_text(ASHBY)[2] == "direct"
    assert not proxy


def test_greenhouse_eu_redirect_uses_proxy_fallback(monkeypatch, proxy):
    eu_board = "https://boards.eu.greenhouse.io/example/jobs/1"
    eu_target = "https://job-boards.eu.greenhouse.io/example/jobs/1"

    def send(request):
        proxy.append(request)
        if str(request.url) == eu_board:
            return httpx.Response(302, headers={"Location": eu_target})
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(
        net, "_proxy_http_client",
        lambda *a, **k: httpx.Client(transport=httpx.MockTransport(send), follow_redirects=False),
    )
    with _run_client() as client:
        status, final_url, body = client.get_text(eu_board)
    assert (status, final_url, body) == (200, eu_target, "ok")
    assert [str(req.url) for req in proxy] == [eu_board, eu_target]


def test_whitespace_proxy_env_var_is_ignored(proxy, monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "   ")
    with _run_client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(ASHBY)
    assert not proxy


def test_invalid_proxy_config_fails_before_charging_budget(monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "socks5://proxy.example:8080")
    with _run_client() as client:
        with pytest.raises(net.HttpError, match="invalid proxy URL or CA file"):
            client.get_text(ASHBY)
        assert client.requests_by_host() == {}
        assert client.requests_made == 0


def test_proxy_ats_hosts_include_all_greenhouse_board_hosts():
    assert set(GREENHOUSE_BOARD_HOSTS).issubset(PROXY_ATS_HOSTS)
