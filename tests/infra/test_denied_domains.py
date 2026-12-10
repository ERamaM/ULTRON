"""The HTTP client never contacts a denied host: not on the first request, not on a redirect hop."""

import httpx
import pytest

from ultron.core.discovery.blocked_sources import blocked_source_domains, is_blocked_host, is_blocked_source
from ultron.infra.net import HttpClient
from ultron.infra.urlpolicy import URLRejected
from ultron.stages import scout_resolve


def _client(handler):
    return HttpClient(
        max_requests=10, max_requests_per_host=10, min_interval_per_host=0,
        resolver=lambda *_: ["93.184.216.34"], transport=httpx.MockTransport(handler),
        denied_domains=("linkedin.com",),
    )


def test_denied_host_is_never_requested():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, text="ok")

    with _client(handler) as client, pytest.raises(URLRejected, match="blocked_source"):
        client.get_text("https://es.linkedin.com/jobs/view/1")
    assert seen == []


def test_redirect_to_a_denied_host_is_not_followed():
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://www.linkedin.com/jobs/view/2"})

    with _client(handler) as client, pytest.raises(URLRejected, match="blocked_source"):
        client.get_text("https://jobs.example.com/apply/1")
    assert seen == ["jobs.example.com"]


@pytest.mark.parametrize("dot", ["。", "．", "｡"])
def test_a_unicode_dot_alias_of_a_denied_host_is_never_requested(dot):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(200, text="ok")

    with _client(handler) as client, pytest.raises(URLRejected, match="blocked_source"):
        client.get_text(f"https://www.linkedin{dot}com/jobs/view/1")
    assert seen == []


def test_a_redirect_to_a_unicode_dot_alias_of_a_denied_host_is_not_followed():
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://linkedin。com/jobs/view/2".encode()})

    with _client(handler) as client, pytest.raises(URLRejected, match="blocked_source"):
        client.get_text("https://jobs.example.com/apply/1")
    assert seen == ["jobs.example.com"]


def test_other_hosts_are_unaffected():
    with _client(lambda request: httpx.Response(200, text="hello")) as client:
        assert client.get_text("https://linkedin.com.example.org/x")[2] == "hello"


def test_bundled_blocklist_covers_retired_and_forbidden_sources():
    domains = blocked_source_domains()
    for host in ("linkedin.com", "indeed.es", "glassdoor.co.uk", "workingnomads.com", "reed.co.uk", "amazon.jobs"):
        assert host in domains
    assert is_blocked_host("WWW.LinkedIn.com.") and not is_blocked_host("") and not is_blocked_host("notlinkedin.com")
    assert not is_blocked_source("http://[::1/broken")


def test_scout_rejects_a_blocked_find_without_any_request():
    resolution = scout_resolve.classify_find("https://www.linkedin.com/jobs/view/4012345678")
    assert (resolution.outcome, resolution.reason) == ("rejected", "blocked_source")


def test_run_clients_deny_the_bundled_blocklist(tmp_path, monkeypatch):
    from ultron.stages import http_factory

    captured = {}
    monkeypatch.setattr(http_factory, "HttpClient", lambda **options: captured.update(options))
    monkeypatch.setattr(http_factory, "load_vendor_budget", lambda run, **_: None)
    run = {"settings": {"max_pages": 1, "max_seeds_per_run": 1, "max_requests_per_host": 1, "ats_api_timeout": 5}}
    http_factory.client_for_run(run)
    assert captured["denied_domains"] == blocked_source_domains()
