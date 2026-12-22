"""The HTTP client never contacts a denied host: not on the first request, not on a redirect hop."""

import httpx
import pytest

from ultron.core.discovery.blocked_sources import blocked_source_domains, is_blocked_host, is_blocked_source
from ultron.infra.net import HttpClient
from ultron.infra.urlpolicy import URLRejected, domain_is_allowed, domain_is_denied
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
    assert {"indeed.*", "glassdoor.*", "michaelpage.*"} <= set(domains)
    for host in ("linkedin.com", "indeed.es", "glassdoor.co.uk", "workingnomads.com", "reed.co.uk", "amazon.jobs"):
        assert is_blocked_host(host)
    assert is_blocked_host("WWW.LinkedIn.com.") and not is_blocked_host("") and not is_blocked_host("notlinkedin.com")
    assert not is_blocked_source("http://[::1/broken")


def test_scout_rejects_a_blocked_find_without_any_request():
    resolution = scout_resolve.classify_find("https://www.linkedin.com/jobs/view/4012345678")
    assert (resolution.outcome, resolution.reason) == ("rejected", "blocked_source")



@pytest.mark.parametrize("host", [
    "www.linkedin.com", "jobs.indeed.co.nz", "indeed.jp", "be.indeed.com",
    "employers.glassdoor.co.in", "glassdoor.com.br", "jobs.michaelpage.com.sg",
    "welcometothejungle.com", "www.infojobs.net", "remote.es", "www.tecnoempleo.com",
    "jobs.arbeitsagentur.de", "workingnomads.com", "www.reed.co.uk", "www.amazon.jobs",
    "jobs.smartrecruiters.com", "jobs.comeet.com", "tenant.careers-page.com", "join.com",
])
def test_owner_sources_are_denied_by_default_without_dns_or_transport(host):
    calls = []

    def resolve(*args):
        calls.append(args)
        return ["93.184.216.34"]

    def respond(request):
        calls.append(request)
        return httpx.Response(200, text="unexpected request")

    assert is_blocked_host(host)
    with (
        HttpClient(max_requests=5, max_requests_per_host=5, min_interval_per_host=0,
                   resolver=resolve, transport=httpx.MockTransport(respond)) as client,
        pytest.raises(URLRejected, match="blocked_source"),
    ):
        client.get_text(f"https://{host}/job/1", allowed_domains=(host,))
    assert not calls


@pytest.mark.parametrize("host", [
    "notindeed.com", "my-glassdoor.co.in", "michaelpage.com.example", "indeed.example.com",
    "linkedin.com.example.org", "remote.example.org", "remotees.com", "example.co.uk",
])
def test_similar_or_unrelated_hosts_are_not_denied(host):
    assert not is_blocked_host(host)


def test_default_and_additional_denials_apply_before_redirect_dns():
    reached = []
    resolved = []

    def handler(request):
        reached.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://search.indeed.com.au/job/1"})

    def resolve(host, _port):
        resolved.append(host)
        return ["93.184.216.34"]

    with HttpClient(max_requests=5, max_requests_per_host=5, min_interval_per_host=0,
                    resolver=resolve, transport=httpx.MockTransport(handler),
                    denied_domains=("another.example",)) as client:
        with pytest.raises(URLRejected, match="blocked_source"):
            client.get_text("https://jobs.example.com/apply/1")
        with pytest.raises(URLRejected, match="blocked_source"):
            client.get_text("https://jobs.another.example/apply/1")
    assert reached == resolved == ["jobs.example.com"]

def test_deny_family_notation_is_not_an_allowlist_wildcard():
    assert domain_is_denied("jobs.brand.co.uk", ("brand.*",))
    assert not domain_is_denied("brand.example.org", ("brand.*",))
    assert not domain_is_allowed("jobs.brand.co.uk", ("brand.*",))
    assert domain_is_allowed("jobs.brand.co.uk", ("brand.co.uk",))


def test_run_clients_deny_bundled_sources_even_with_additional_denials():
    from ultron.stages import http_factory

    def unexpected_request(request):
        pytest.fail(f"unexpected HTTP request to {request.url.host}")

    run = {"settings": {"max_pages": 1, "max_seeds_per_run": 1, "max_requests_per_host": 1, "ats_api_timeout": 5}}
    with (
        http_factory.client_for_run(run, transport=httpx.MockTransport(unexpected_request),
                                    resolver=lambda *_: ["93.184.216.34"], denied_domains=("another.example",)) as client,
        pytest.raises(URLRejected, match="blocked_source"),
    ):
        client.get_text("https://remote.es/jobs")
