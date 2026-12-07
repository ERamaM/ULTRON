"""Factorial boards live on each company's careers site, on its home-country Factorial domain."""

from __future__ import annotations

from ultron.core.ats.board_policy import vendor_domains
from ultron.core.ats.clients import factorial
from ultron.core.ats.registry import extract_seed_from_url
from ultron.infra.urlpolicy import domain_is_allowed

_SITE = """
<ul>
<li class='job-offer-item w-full' data-is-remote='false' data-location-key='city:madrid'
    data-job-postings-url='https://acme.factorial.es/job_posting/senior-accountant-1'>
  <span><div class="font-bold">Senior Accountant</div></span></li>
<li class='job-offer-item' data-is-remote='true' data-location-key=''
    data-job-postings-url='https://acme.factorial.es/job_posting/product-owner-2'>
  <span><div>Product   Owner</div></span></li>
<li class='job-offer-item' data-job-postings-url='https://evil.example/job_posting/3'><span><div>Off host</div></span></li>
<li class='job-offer-item' data-job-postings-url='http://acme.factorial.es/job_posting/4'><span><div>Plain http</div></span></li>
</ul>
"""


class _Client:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def request_text(self, url, timeout=None):
        self.calls.append(url)
        page = self.pages.get(url)
        if page is None:
            raise RuntimeError("404")
        return page

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        self.calls.append(url)
        raise RuntimeError("404")


# Live (campaign E13): Nextail, Playtomic and ABA English boards on factorial.es/factorialhr.es were never recognised.
def test_careers_site_hosts_are_factorial_boards():
    for url, board in (("https://nextaillabs.factorial.es/", "nextaillabs"),
                       ("https://playtomic.factorial.es/job_posting/x-1", "playtomic"),
                       ("https://aba-english.factorialhr.es/", "aba-english"),
                       ("https://jobs.factorialhr.com/acme", "acme")):
        seed = extract_seed_from_url(url, "")
        assert seed is not None and (seed.ats, seed.board_identifier) == ("factorial", board)


def test_parse_careers_site_keeps_factorial_https_postings_only():
    jobs = factorial.parse_careers_site(_SITE)
    assert [(j.title, j.location) for j in jobs] == [("Senior Accountant", "Madrid"), ("Product Owner", "Remote")]


def test_client_reads_the_careers_site_first():
    client = _Client({"https://acme.factorialhr.com/": _SITE})
    jobs = factorial.fetch_factorial_jobs("acme", client=client)
    assert len(jobs) == 2 and client.calls == ["https://acme.factorialhr.com/"]


def test_client_falls_back_to_the_legacy_page_when_the_site_lists_nothing():
    legacy = '<a class="job-card__title" href="/job/1">Legacy role</a>'
    client = _Client({"https://acme.factorialhr.com/": "<html></html>", "https://jobs.factorialhr.com/acme": legacy})
    assert factorial.fetch_factorial_jobs("acme", client=client)[0].title == "Legacy role"


def test_careers_site_url_rejects_unsafe_slugs():
    assert factorial.careers_site_url("acme") == "https://acme.factorialhr.com/"
    assert factorial.careers_site_url("evil.com/x") == ""
    assert factorial.careers_site_url("") == ""


# Issue #201: since the rebrand, careers sites without a country domain redirect to "<slug>.factorial.com".
def test_factorial_com_careers_sites_are_factorial_boards():
    for url, board in (("https://irisai.factorial.com/", "irisai"),
                       ("https://irisai.factorial.com/job_posting/senior-researcher-267398", "irisai")):
        seed = extract_seed_from_url(url, "")
        assert seed is not None and (seed.ats, seed.board_identifier) == ("factorial", board)
    for marketing in ("https://factorial.com/", "https://www.factorial.com/pricing", "https://api.factorial.com/x"):
        seed = extract_seed_from_url(marketing, "")
        assert seed is None or seed.ats != "factorial"


def test_factorial_com_is_a_vendor_host_and_other_hosts_are_not():
    allowed = vendor_domains("factorial")
    assert domain_is_allowed("irisai.factorial.com", allowed)
    assert not domain_is_allowed("factorial.com.evil.example", allowed)
    assert not domain_is_allowed("evilfactorial.com", allowed)


def test_parse_careers_site_keeps_factorial_com_postings():
    html = _SITE.replace("acme.factorial.es", "acme.factorial.com")
    assert [j.apply_url for j in factorial.parse_careers_site(html)] == [
        "https://acme.factorial.com/job_posting/senior-accountant-1",
        "https://acme.factorial.com/job_posting/product-owner-2",
    ]


def test_company_page_without_postings_is_an_empty_board_with_no_legacy_requests():
    empty_page = (
        "<html><script src='https://assets.factorialhr.com/ats/packs/js/CompanyPages/index-1.js'></script>"
        "<div class='relative bg-gray-25 z-30' id='jobs'></div></html>"
    )
    client = _Client({"https://acme.factorialhr.com/": empty_page})
    assert factorial.fetch_factorial_jobs("acme", client=client) == []
    assert client.calls == ["https://acme.factorialhr.com/"]


def test_unreachable_careers_site_still_tries_the_legacy_board():
    legacy = '<a class="job-card__title" href="https://jobs.factorialhr.com/acme/job/1">Legacy role</a>'
    client = _Client({"https://jobs.factorialhr.com/acme": legacy})
    jobs = factorial.fetch_factorial_jobs("acme", client=client)
    assert [j.apply_url for j in jobs] == ["https://jobs.factorialhr.com/acme/job/1"]
    assert client.calls[0] == "https://acme.factorialhr.com/"
