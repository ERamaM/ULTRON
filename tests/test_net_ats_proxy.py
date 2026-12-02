"""The opt-in ATS proxy is limited to fixed public origins and DNS failures."""

from __future__ import annotations

import ssl

import httpx
import pytest

from ultron.infra import net

ASHBY = "https://api.ashbyhq.com/posting-api/job-board/example"


def _failed_dns(host: str, port: int) -> tuple[str, ...]:
    raise OSError("no local DNS")


def _client(resolver=_failed_dns, **kwargs) -> net.HttpClient:
    return net.HttpClient(
        max_requests=10, max_requests_per_host=10, min_interval_per_host=0, resolver=resolver, **kwargs,
    )


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "http://proxy.example:8080")
    requests = []

    def make_client(proxy, cafile):
        def send(request):
            requests.append(request)
            return httpx.Response(200, json={"jobs": []})

        return httpx.Client(transport=httpx.MockTransport(send), follow_redirects=False)

    monkeypatch.setattr(net, "_ats_proxy_client", make_client)
    return requests


def test_opt_in_proxy_on_dns_failure_charges_the_original_host(proxy):
    with _client() as client:
        assert client.request_json(ASHBY) == {"jobs": []}
        assert client.requests_by_host() == {"api.ashbyhq.com": 1}
    (request,) = proxy
    assert str(request.url) == ASHBY
    assert request.method == "GET"


def test_standard_environment_proxy_alone_does_not_opt_in(proxy, monkeypatch):
    monkeypatch.delenv("ULTRON_ATS_HTTPS_PROXY")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    with _client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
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
    with _client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(url)
    assert not proxy


def test_non_public_dns_answer_does_not_enable_the_proxy(proxy):
    with _client(lambda host, port: ("127.0.0.1",)) as client, pytest.raises(
        net.URLRejected, match="non_public_address",
    ):
        client.get_text(ASHBY)
    assert not proxy


@pytest.mark.parametrize("kwargs", [{"method": "POST"}, {"headers": {"Authorization": "test-token"}}])
def test_proxy_does_not_forward_mutations_or_caller_headers(proxy, kwargs):
    with _client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.request_json(ASHBY, **kwargs)
    assert not proxy


def test_proxy_redirect_reenters_url_validation(monkeypatch, proxy):
    def send(request):
        proxy.append(request)
        return httpx.Response(302, headers={"Location": "https://localhost/"})

    monkeypatch.setattr(
        net, "_ats_proxy_client", lambda *_: httpx.Client(transport=httpx.MockTransport(send)),
    )
    with _client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(ASHBY)
    assert len(proxy) == 1


def test_proxy_keeps_certificate_and_hostname_verification():
    context = net._proxy_tls_context(None)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_invalid_proxy_url_error_does_not_include_credentials():
    with pytest.raises(net.HttpError, match=r"^invalid ULTRON_ATS_HTTPS_PROXY or ULTRON_ATS_PROXY_CA_FILE$") as exc:
        net._ats_proxy_client("socks5://user:secret@proxy.example:8080", None)
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_proxy_client_initializes_for_supported_schemes(scheme):
    with net._ats_proxy_client(f"{scheme}://proxy.example:8080", None) as client:
        assert not client.follow_redirects


def test_public_dns_answer_still_uses_pinned_transport(proxy, monkeypatch):
    def send(request):
        assert request.extensions[net.PINNED_ADDRESSES] == ("93.184.216.34",)
        return httpx.Response(200, text="direct")

    monkeypatch.setattr(net, "PinnedTransport", lambda: httpx.MockTransport(send))
    with _client(lambda host, port: ("93.184.216.34",)) as client:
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
        net, "_ats_proxy_client", lambda *_: httpx.Client(transport=httpx.MockTransport(send), follow_redirects=False),
    )
    with _client() as client:
        status, final_url, body = client.get_text(eu_board)
    assert (status, final_url, body) == (200, eu_target, "ok")
    assert [str(req.url) for req in proxy] == [eu_board, eu_target]


def test_whitespace_proxy_env_var_is_ignored(proxy, monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "   ")
    with _client() as client, pytest.raises(net.URLRejected, match="dns_resolution_failed"):
        client.get_text(ASHBY)
    assert not proxy


def test_invalid_proxy_config_fails_before_charging_budget(monkeypatch):
    monkeypatch.setenv("ULTRON_ATS_HTTPS_PROXY", "socks5://proxy.example:8080")
    with _client() as client:
        with pytest.raises(net.HttpError, match="invalid ULTRON_ATS_HTTPS_PROXY"):
            client.get_text(ASHBY)
        assert client.requests_by_host() == {}
        assert client.requests_made == 0


def test_proxy_ats_hosts_include_all_greenhouse_board_hosts():
    from ultron.core.ats.registry import GREENHOUSE_BOARD_HOSTS

    assert set(GREENHOUSE_BOARD_HOSTS).issubset(net._PROXY_ATS_HOSTS)
