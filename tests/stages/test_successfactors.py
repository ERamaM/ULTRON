"""Exercise the DNS-verified SuccessFactors path with a completely offline HTTP transport."""

from __future__ import annotations

import json
from xml.sax.saxutils import escape

import httpx
import pytest

from ultron.core.ats import successfactors_host
from ultron.core.ats.clients import AtsClientError, fetch_vendor_jobs
from ultron.core.ats.clients.successfactors import SuccessFactorsPages
from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR
from ultron.core.models import AtsBoardSeed
from ultron.infra.net import HttpClient, HttpError, URLRejected
from ultron.seeds.verify import Proposal, verify_proposal
from ultron.stages.discover import posting_candidate
from ultron.stages.fetch import fetch_posting

HOST = "careers.example.org"
ORIGIN = f"https://{HOST}"
JOB = f"{ORIGIN}/job/Senior-Finance-Engineer/482/"
ROBOTS = "User-agent: *\nDisallow: /services/\nDisallow: /job/*/private\n"


def _client(handler, *, ip="93.184.216.34"):
    return HttpClient(
        max_requests=15,
        max_requests_per_host=15,
        transport=httpx.MockTransport(handler),
        resolver=lambda _host, _port: [ip],
        min_interval_per_host=0,
        sleep=lambda _delay: None,
    )


def _sitemap(*urls):
    return '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
        f"<url><loc>{escape(url)}</loc></url>" for url in urls
    ) + "</urlset>"


@pytest.fixture
def verify_dns(monkeypatch):
    def cname(host):
        if host == HOST:
            return "example.jobs2web.com."
        return None

    monkeypatch.setattr(successfactors_host, "resolve_cname", cname)


def test_lists_only_same_host_robots_permitted_jobs_and_parses_actual_title(verify_dns):
    seen = []
    description = "Build systems that support forecasting and financial planning. " * 12

    def response(request):
        seen.append((request.url.host, request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=_sitemap(
                JOB, f"{ORIGIN}/services/rss/job", f"{ORIGIN}/job/engineer/private",
                "https://sub.careers.example.org/job/Engineer/123/",
                f"{ORIGIN}/job/%2e%2e/services/", f"{ORIGIN}/job/a%2fb/99/",
            ))
        assert str(request.url) == JOB
        structured = json.dumps({
            "@context": "https://schema.org", "@type": "JobPosting",
            "title": "Finance Systems Engineer", "description": description,
            "hiringOrganization": {"@type": "Organization", "name": "Acme"},
        })
        return httpx.Response(200, text=f'<script type="application/ld+json">{structured}</script><p>{description}</p>')

    with _client(response) as client:
        proposal = Proposal(company="Acme", ats=SUCCESSFACTORS_VENDOR, board=HOST)
        verified = verify_proposal(proposal, client=client, timeout=5)
        assert verified.seed is not None
        assert verified.seed.board_identifier == HOST
        assert [p.apply_url for p in verified.jobs] == [JOB]
        candidate = posting_candidate(verified.seed, verified.jobs[0])
        assert candidate is not None
        pages = SuccessFactorsPages()
        result = fetch_posting(candidate, client, [], successfactors_pages=pages)
        assert result.job is not None
        assert result.job.title == "Finance Systems Engineer"
        assert result.ats_fingerprint is True
        missing = candidate.model_copy(update={"normalized_url": f"{ORIGIN}/job/Unlisted/12"})
        assert fetch_posting(missing, client, [], successfactors_pages=pages).error["error"] == (
            "successfactors_posting_not_listed"
        )

    assert seen == [
        (HOST, "/robots.txt"), (HOST, "/sitemap.xml"),
        (HOST, "/robots.txt"), (HOST, "/sitemap.xml"), (HOST, "/job/Senior-Finance-Engineer/482/"),
    ]


def test_unverified_domain_never_falls_back_to_careers_page(monkeypatch):
    monkeypatch.setattr(successfactors_host, "resolve_cname", lambda _host: "other.example.net.")
    with _client(lambda _request: pytest.fail("unverified board reached the transport")) as client:
        proposal = Proposal(company="Acme", ats=SUCCESSFACTORS_VENDOR, careers_url=ORIGIN)
        assert verify_proposal(proposal, client=client, timeout=5).seed is None
        assert client.requests_made == 0


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.1.1", "fe80::1"])
def test_private_addresses_are_denied_even_with_vendor_dns_proof(verify_dns, ip):
    with (
        _client(lambda _request: pytest.fail("non-public address reached the transport"), ip=ip) as client,
        pytest.raises(URLRejected, match="non_public_address"),
    ):
        fetch_vendor_jobs(SUCCESSFACTORS_VENDOR, HOST, client=client, timeout=5)


@pytest.mark.parametrize("path", ["/sitemap.xml", "/job/"])
def test_robots_can_disallow_access_before_sitemap_request(verify_dns, path):
    with (
        _client(lambda request: httpx.Response(200, text=f"User-agent: *\nDisallow: {path}\n")
                 if request.url.path == "/robots.txt" else pytest.fail("disallowed sitemap requested")) as client,
        pytest.raises(AtsClientError, match="successfactors_robots_disallows_board"),
    ):
        fetch_vendor_jobs(SUCCESSFACTORS_VENDOR, HOST, client=client, timeout=5)


@pytest.mark.parametrize("redirect", [f"{ORIGIN}/services/forbidden", "https://sub.careers.example.org/job/a/7"])
def test_job_redirects_are_not_followed(verify_dns, redirect):
    def response(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=_sitemap(JOB))
        assert str(request.url) == JOB
        return httpx.Response(302, headers={"Location": redirect})

    with _client(response) as client:
        with pytest.raises(HttpError, match="HTTP 302"):
            SuccessFactorsPages().request(HOST, JOB, client)
        assert client.requests_made == 3


def test_candidate_board_must_match_the_exact_url_host():
    seed = AtsBoardSeed(seed_id=f"{SUCCESSFACTORS_VENDOR}:{HOST}", company="Example",
                        ats=SUCCESSFACTORS_VENDOR, board_identifier=HOST)
    url = "https://sub.careers.example.org/job/Writer/51"
    with (
        _client(lambda _request: pytest.fail("different host reached the transport")) as client,
        pytest.raises(URLRejected, match="invalid_successfactors_posting"),
    ):
        SuccessFactorsPages().request(seed.board_identifier, url, client)
