"""Port of MARK III test_ats_client_parsing.py for the 16 remaining vendors."""

from __future__ import annotations

from typing import get_args

import pytest

from ultron.core.ats.clients import FETCHERS, AtsClientError, fetch_vendor_jobs
from ultron.core.ats.clients.base import extract_between, locator_has_host, locator_url, parse_card_listings
from ultron.core.models import AtsBoardSeed
from ultron.infra.net import RequestBudgetExceeded


class FakeClient:
    def __init__(self, json_value=None, text_value=""):
        self.json_value = json_value
        self.text_value = text_value
        self.urls: list[str] = []

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        self.urls.append(url)
        return self.json_value

    def request_text(self, url, timeout=None):
        self.urls.append(url)
        if isinstance(self.text_value, Exception):
            raise self.text_value
        return self.text_value


# FR-1: host-style boards must live on the vendor's own domain (a custom domain is "invalid_board").
HOST_BOARDS = {"icims": "careers-acme.icims.com", "taleo": "acme.taleo.net"}


def _fields(postings):
    return [(p.title, p.apply_url, p.location, p.posted_at) for p in postings]


def fetch(vendor, board, client):
    return fetch_vendor_jobs(vendor, board, client=client, timeout=5)


def test_all_22_vendors_registered():
    assert set(FETCHERS) == set(get_args(AtsBoardSeed.model_fields["ats"].annotation))
    assert len(FETCHERS) == 22


def test_recruitee_parses_offers():
    payload = {
        "offers": [
            {
                "title": "ML Engineer",
                "careers_url": "https://acme.recruitee.com/o/ml",
                "location": "Remote",
                "published_at": "2026-01-01",
            },
            {"title": "No URL"},
            {
                "title": "By url key",
                "url": "https://acme.recruitee.com/o/x",
                "location_name": "Madrid",
                "created_at": "2026-02-02",
            },
        ]
    }
    assert _fields(fetch("recruitee", "acme", FakeClient(payload))) == [
        ("ML Engineer", "https://acme.recruitee.com/o/ml", "Remote", "2026-01-01"),
        ("By url key", "https://acme.recruitee.com/o/x", "Madrid", "2026-02-02"),
    ]


def test_teamtailor_parses_attributes_and_path():
    payload = {
        "data": [
            {
                "attributes": {
                    "title": "Data Scientist",
                    "path": "/jobs/1",
                    "location": "Berlin",
                    "created_at": "2026-03-03",
                }
            },
            {
                "attributes": {
                    "name": "By name",
                    "careers_url": "https://x.teamtailor.com/jobs/2",
                    "published_at": "2026-04-04",
                }
            },
        ]
    }
    assert _fields(fetch("teamtailor", "x", FakeClient(payload))) == [
        ("Data Scientist", "https://x.teamtailor.com/jobs/1", "Berlin", "2026-03-03"),
        ("By name", "https://x.teamtailor.com/jobs/2", "", "2026-04-04"),
    ]


def test_homerun_builds_url_from_slug():
    payload = {"jobs": [{"title": "Eng", "slug": "eng-role", "location": "Remote EU"}]}
    assert _fields(fetch("homerun", "acme", FakeClient(payload))) == [
        ("Eng", "https://acme.homerun.co/eng-role", "Remote EU", None),
    ]


def test_breezy_builds_url_from_slug_with_p_segment():
    payload = [{"name": "Eng", "slug": "eng-1", "location": {"name": "Remote"}}]
    assert _fields(fetch("breezy", "acme", FakeClient(payload))) == [
        ("Eng", "https://acme.breezy.hr/p/eng-1", "Remote", None),
    ]


def test_workable_widget_api():
    payload = {
        "jobs": [
            {
                "title": "MLOps",
                "url": "https://apply.workable.com/acme/j/AB",
                "location": "Remote",
                "published": "2026-05-05",
            }
        ]
    }
    client = FakeClient(payload)
    assert _fields(fetch("workable", "acme", client)) == [
        ("MLOps", "https://apply.workable.com/acme/j/AB", "Remote", "2026-05-05"),
    ]
    assert client.urls == ["https://apply.workable.com/api/v1/widget/accounts/acme?details=true"]


def test_smartrecruiters_paginates_and_builds_url():
    page = {"content": [{"name": "AI Eng", "id": "123", "location": {"city": "Remote"}, "releasedDate": "2026-06-06"}]}

    class Paged(FakeClient):
        def request_json(self, url, method="GET", json_body=None, timeout=None):
            self.urls.append(url)
            return page if len(self.urls) == 1 else {"content": []}

    assert _fields(fetch("smartrecruiters", "acme", Paged())) == [
        ("AI Eng", "https://careers.smartrecruiters.com/acme/123", "Remote", "2026-06-06"),
    ]


def test_smartrecruiters_empty_first_page_fails_closed():
    with pytest.raises(AtsClientError, match="board_not_found"):
        fetch("smartrecruiters", "nonexistent-slug", FakeClient({"offset": 0, "totalFound": 0, "content": []}))


def test_workable_merges_location_rows_for_the_same_posting():
    job = {"title": "Support Specialist", "url": "https://apply.workable.com/j/1234AB", "telecommuting": True,
           "published_on": "2026-09-16", "created_at": "2026-09-12"}
    rows = [dict(job, locations=[{"country": country, "hidden": hidden}])
            for country, hidden in [("Poland", False), ("United Kingdom", False), ("Ireland", True)]]
    posting, = fetch("workable", "acme", FakeClient({"jobs": rows}))
    assert (posting.location, posting.remote_hint, posting.posted_at) == (
        "Poland; United Kingdom", "Remote", "2026-09-16",
    )


def test_smartrecruiters_uses_full_location_and_explicit_workplace():
    rows = [
        {"name": "Engineer", "id": "123", "location": {
            "city": "Bundoora", "country": "au", "fullLocation": "Bundoora, Victoria, Australia", "hybrid": True,
        }},
        {"name": "Technician", "id": "456", "location": {"city": "Madrid", "remote": True}},
        {"name": "Technician", "id": "678", "department": {"name": "Operations"}},
    ]
    postings = fetch("smartrecruiters", "acme", FakeClient({"content": rows}))
    assert [(p.location, p.remote_hint) for p in postings] == [
        ("Bundoora, Victoria, Australia", "Hybrid"), ("Madrid", "Remote"), ("", ""),
    ]


@pytest.mark.parametrize("vendor", ["recruitee", "teamtailor", "homerun", "breezy", "workable"])
def test_empty_payload_yields_no_postings(vendor):
    assert fetch(vendor, "acme", FakeClient({})) == []


def test_personio_parses_xml_and_builds_job_url():
    xml = (
        '<?xml version="1.0"?><workzag-jobs>'
        "<position><id>7</id><name>Engineer</name><office>Berlin</office><createdAt>2026-01-01</createdAt></position>"
        "<position><id>8</id><name></name></position></workzag-jobs>"
    )
    out = fetch("personio", "acme", FakeClient(text_value=xml))
    assert _fields(out) == [("Engineer", "https://acme.jobs.personio.de/job/7", "Berlin", "2026-01-01")]


def test_personio_rejects_xml_entity_bombs():
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
        "<workzag-jobs>&b;</workzag-jobs>"
    )
    with pytest.raises(AtsClientError):
        fetch("personio", "acme", FakeClient(text_value=bomb))


def test_personio_transport_failure_raises():
    with pytest.raises(AtsClientError):
        fetch("personio", "acme", FakeClient(text_value=RuntimeError("down")))


def test_personio_falls_back_to_search_json_when_xml_is_disabled():
    # Issue #176: hakuna answered 404 on /xml while its careers page listed jobs through search.json.
    jobs = [{"id": 602632, "name": "Partner Acquisition Manager", "office": "Berlin"}, {"id": "x", "name": "Bad"},
            {"id": 9, "name": ""}, "junk"]
    client = FakeClient(json_value=jobs, text_value=RuntimeError("HTTP 404"))
    out = fetch("personio", "hakuna", client)
    assert _fields(out) == [("Partner Acquisition Manager", "https://hakuna.jobs.personio.de/job/602632", "Berlin", None)]
    assert client.urls[-1] == "https://hakuna.jobs.personio.de/search.json"


def test_personio_search_json_with_no_jobs_is_an_empty_board():
    assert fetch("personio", "hakuna", FakeClient(json_value=[], text_value=RuntimeError("HTTP 404"))) == []


def test_personio_removed_board_still_raises_the_feed_error():
    class Gone(FakeClient):
        def request_json(self, url, method="GET", json_body=None, timeout=None):
            self.urls.append(url)
            raise RuntimeError("HTTP 404 search")

    with pytest.raises(AtsClientError, match="HTTP 404 feed"):
        fetch("personio", "clidrive", Gone(text_value=RuntimeError("HTTP 404 feed")))


def test_jobvite_parses_html():
    html = 'x jv-job-list <a href="https://jobs.jobvite.com/acme/job/1" data-title="Dev" data-location="Madrid">'
    out = fetch("jobvite", "acme", FakeClient(text_value=html))
    assert _fields(out) == [("Dev", "https://jobs.jobvite.com/acme/job/1", "Madrid", None)]


def test_jazzhr_parses_listing():
    html = 'junk job-listing <a href="/apply/1/dev">x</a><span class="job-title">Dev</span>'
    out = fetch("jazzhr", "acme", FakeClient(text_value=html))
    assert [(p.title, p.apply_url) for p in out] == [("Dev", "https://acme.applytojob.com/apply/1/dev")]


def test_jazzhr_preserves_absolute_href():
    html = 'junk job-listing <a href="https://acme.applytojob.com/apply/2/ml">x</a><span class="job-title">ML</span>'
    out = fetch("jazzhr", "acme", FakeClient(text_value=html))
    assert [(p.title, p.apply_url) for p in out] == [("ML", "https://acme.applytojob.com/apply/2/ml")]


def test_bamboohr_json_api():
    payload = {"result": [{"id": 5, "jobOpeningName": "Dev", "location": {"city": "Madrid"}}]}
    out = fetch("bamboohr", "acme", FakeClient(payload))
    assert _fields(out) == [("Dev", "https://acme.bamboohr.com/careers/5", "Madrid", None)]


def test_bamboohr_html_fallback():
    html = (
        '<div><a class="BambooHR-ATS-Jobs-Item-Title" href="/careers/9">QA</a>'
        '<span class="BambooHR-ATS-Jobs-Item-Location">Remote</span></div>'
    )
    out = fetch("bamboohr", "acme", FakeClient({}, html))
    assert _fields(out) == [("QA", "https://acme.bamboohr.com/careers/9", "Remote", None)]


def test_bamboohr_empty_json_list_is_an_empty_board_without_the_html_fallback():
    client = FakeClient({"result": []}, "<html>never read</html>")
    assert fetch("bamboohr", "acme", client) == []
    assert client.urls == ["https://acme.bamboohr.com/careers/list"]


class _UnknownBambooTenant(FakeClient):
    # An unknown tenant redirects to the vendor's marketing site: the JSON call fails, the page is marketing HTML.
    def request_json(self, url, method="GET", json_body=None, timeout=None):
        self.urls.append(url)
        raise ValueError("response was not valid JSON")

    def request_text(self, url, timeout=None):
        self.urls.append(url)
        return "<html><body><h1>HR software for growing teams</h1><a href='/pricing'>Pricing</a></body></html>"


def test_bamboohr_unknown_tenant_is_not_an_empty_board():
    # It used to come back as a board with zero jobs, so `seeds verify` verified any made-up slug.
    with pytest.raises(AtsClientError, match="board_not_found"):
        fetch("bamboohr", "made-up-tenant", _UnknownBambooTenant())


def test_factorial_json_api():
    payload = {"jobs": [{"title": "Dev", "url": "https://jobs.factorialhr.com/acme/1"}]}
    assert len(fetch("factorial", "acme", FakeClient(payload))) == 1


def test_pinpoint_json_api():
    payload = {"jobs": [{"title": "Dev", "url": "https://acme.pinpointhq.com/postings/1", "location": "Remote"}]}
    assert _fields(fetch("pinpoint", "acme", FakeClient(payload)))[0][0] == "Dev"


def test_pinpoint_reads_postings_json_data():
    # Issue #176: /api/jobs answers 404 on every board; postings.json serves {"data": [...]} with object locations.
    payload = {"data": [
        {"title": "Solutions Engineer", "url": "https://carto.pinpointhq.com/en/postings/0f0c",
         "workplace_type_text": "Fully remote", "location": {"city": "New York", "name": "USA"}},
        {"title": "Analyst", "path": "/en/postings/abc", "location": {"city": "", "name": "Spain"}},
        {"title": "", "url": "https://carto.pinpointhq.com/en/postings/x"}, "junk",
    ]}
    client = FakeClient(payload)
    out = fetch("pinpoint", "carto", client)
    assert client.urls[0] == "https://carto.pinpointhq.com/postings.json"
    assert [(p.title, p.apply_url, p.location, p.remote_hint) for p in out] == [
        ("Solutions Engineer", "https://carto.pinpointhq.com/en/postings/0f0c", "New York, USA", "Fully remote"),
        ("Analyst", "https://carto.pinpointhq.com/en/postings/abc", "Spain", ""),
    ]


def test_comeet_parses_positions():
    html = '<a href="/jobs/acme/AB.123/CD.456/dev-role">Dev Role</a><a href="/jobs/acme/x">skip</a>'
    out = fetch("comeet", "acme", FakeClient(text_value=html))
    assert [(p.title, p.apply_url) for p in out] == [
        ("Dev Role", "https://www.comeet.co/jobs/acme/AB.123/CD.456/dev-role")
    ]


def test_icims_paginates_until_empty():
    html = (
        '<a class="iCIMS_JobsTable_title" href="/jobs/1/dev">Dev</a>'
        '<span class="iCIMS_JobsTable_location">Madrid</span>'
    )

    class Paged(FakeClient):
        def request_text(self, url, timeout=None):
            self.urls.append(url)
            return html if "pr=0" in url else ""

    out = fetch("icims", "careers-acme.icims.com", Paged())
    assert _fields(out) == [("Dev", "https://careers-acme.icims.com/jobs/1/dev", "Madrid", None)]


# A current iCIMS portal: /jobs/search is an iframe wrapper (scripts only); the listings come with in_iframe=1
# as job cards whose anchor wraps an <h3> title and whose location sits in the card header.
_ICIMS_WRAPPER = (
    "<html><head><script src='https://cdn.icims.example/portal/utils.js'></script></head>"
    "<body><iframe id='icims_content_iframe' src='/jobs/search?in_iframe=1'></iframe></body></html>"
)
_ICIMS_CARDS = """
<ul class="container-fluid iCIMS_JobsTable">
<li class="iCIMS_JobCardItem"><div class="row">
<div class="col-xs-6 header left"><span class="sr-only field-label">Job Locations</span><span>IE-Dublin</span></div>
<div class="col-xs-12 title">
<a href="https://careers-acme.icims.com/jobs/101/staff-nurse/job?in_iframe=1" class="iCIMS_Anchor" title="101 - Staff Nurse">
<span class="sr-only field-label">Job Title</span><h3>Staff Nurse</h3></a></div>
<div class="col-xs-12 description">Synthetic card description.</div>
</div></li>
<li class="iCIMS_JobCardItem"><div class="row">
<div class="col-xs-6 header left"><span class="sr-only field-label">Job Locations</span><span>IE-Cork</span></div>
<div class="col-xs-12 title">
<a href="/jobs/102/clinical-nurse-manager/job?in_iframe=1" class="iCIMS_Anchor" title="102 - Clinical Nurse Manager">
<span class="sr-only field-label">Job Title</span><h3>Clinical Nurse Manager</h3></a></div>
</div></li>
</ul>
"""


class _IcimsPortal(FakeClient):
    def request_text(self, url, timeout=None):
        self.urls.append(url)
        if "in_iframe=1" not in url:
            return _ICIMS_WRAPPER
        return _ICIMS_CARDS if "pr=0" in url else '<ul class="iCIMS_JobsTable"></ul>'


def test_icims_reads_job_cards_from_the_iframe_listing():
    client = _IcimsPortal()
    out = fetch("icims", "careers-acme.icims.com", client)
    assert _fields(out) == [
        ("Staff Nurse", "https://careers-acme.icims.com/jobs/101/staff-nurse/job?in_iframe=1", "IE-Dublin", None),
        ("Clinical Nurse Manager", "https://careers-acme.icims.com/jobs/102/clinical-nurse-manager/job?in_iframe=1",
         "IE-Cork", None),
    ]
    assert client.urls[0] == "https://careers-acme.icims.com/jobs/search?pr=0&in_iframe=1"


def test_icims_wrapper_page_without_listings_is_unparseable_not_empty():
    # The wrapper alone used to come back as a board with zero jobs, so a live board looked empty.
    with pytest.raises(AtsClientError, match="unparseable_board"):
        fetch("icims", "careers-acme.icims.com", FakeClient(text_value=_ICIMS_WRAPPER))


def test_icims_empty_listing_table_is_an_empty_board():
    assert fetch("icims", "careers-acme.icims.com", FakeClient(text_value='<ul class="iCIMS_JobsTable"></ul>')) == []


def test_taleo_parses_cards():
    html = '<a class="jobTitle-link" href="/job/1">Dev</a>'
    out = fetch("taleo", "acme.taleo.net", FakeClient(text_value=html))
    assert [(p.title, p.apply_url) for p in out] == [("Dev", "https://acme.taleo.net/job/1")]


@pytest.mark.parametrize("html", [
    "<html><body><p>There are currently no open positions.</p></body></html>",
    "<html><body><div class='empty'>No jobs correspond to your search criteria.</div></body></html>",
])
def test_taleo_empty_board_is_an_empty_list(html):
    assert fetch("taleo", "acme.taleo.net", FakeClient(text_value=html)) == []


@pytest.mark.parametrize("html", [
    "",
    "<html><head><script src='/careersection/app.js'></script></head><body><div id='app'></div></body></html>",
    "<html><body><a class='other-link' href='/job/1'>Dev</a></body></html>",
])
def test_taleo_markup_without_listings_is_unparseable_not_empty(html):
    # A script-rendered or changed career section must not look like a board with no jobs.
    with pytest.raises(AtsClientError, match="unparseable_board"):
        fetch("taleo", "acme.taleo.net", FakeClient(text_value=html))


@pytest.mark.parametrize("vendor", ["icims", "taleo"])
def test_browser_only_fetch_failure_is_an_error_not_an_empty_board(vendor):
    with pytest.raises(AtsClientError, match="browser_fallback_unavailable"):
        fetch(vendor, HOST_BOARDS[vendor], FakeClient(text_value=RuntimeError("down")))


@pytest.mark.parametrize("vendor", ["workday", "icims", "taleo", "comeet"])
def test_invalid_locator_still_raises(vendor):
    with pytest.raises(AtsClientError):
        fetch(vendor, "", FakeClient())


def test_base_helpers():
    assert locator_url("acme.io", "a", "/b/") == "https://acme.io/a/b"
    assert locator_has_host("a.b/c") and not locator_has_host("acme")
    assert extract_between("x[abc]y", "[", "]") == "abc"
    assert parse_card_listings('<a class="t" href="/x">T</a>', "t") == [{"title": "T", "href": "/x", "location": ""}]


@pytest.mark.parametrize("vendor", ["comeet", "icims", "taleo", "lever", "personio", "jobvite"])
def test_budget_stop_propagates_from_broad_catch_clients(vendor):
    stop = RequestBudgetExceeded("spent", scope="host", host="x")

    class Budget(FakeClient):
        def request_json(self, url, method="GET", json_body=None, timeout=None):
            raise stop

        def request_text(self, url, timeout=None):
            raise stop

    with pytest.raises(RequestBudgetExceeded) as info:
        fetch(vendor, HOST_BOARDS.get(vendor, "acme"), Budget())
    assert info.value.scope == "host"


def test_teamtailor_falls_back_to_jobs_rss_on_404():
    from ultron.infra.net import HttpError

    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>
      <item>
        <title>Ingeniero de Procesos</title>
        <link>https://ingeteam.teamtailor.com/jobs/123-proceso</link>
        <pubDate>Fri, 13 Nov 2026 10:00:00 +0100</pubDate>
        <remoteStatus>fully</remoteStatus>
        <tt:locations><tt:location><tt:city>Bilbao</tt:city><tt:country>Spain</tt:country></tt:location></tt:locations>
      </item>
    </channel></rss>"""

    class RssFallbackClient(FakeClient):
        def request_json(self, url, method="GET", json_body=None, timeout=None):
            self.urls.append(url)
            raise HttpError("HTTP 404", status_code=404)

    out = fetch("teamtailor", "ingeteam", RssFallbackClient(text_value=rss))
    assert len(out) == 1
    assert out[0].title == "Ingeniero de Procesos"
    assert out[0].apply_url == "https://ingeteam.teamtailor.com/jobs/123-proceso"
    assert out[0].location == "Bilbao, Spain"
    assert out[0].remote_hint == "Remote"


def test_teamtailor_rss_rejects_xml_entity_bombs():
    from ultron.infra.net import HttpError

    bomb = (
        '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>'
        "<rss><item><title>&b;</title><link>https://x.teamtailor.com/jobs/1</link></item></rss>"
    )

    class RssBombClient(FakeClient):
        def request_json(self, url, method="GET", json_body=None, timeout=None):
            raise HttpError("HTTP 404", status_code=404)

    with pytest.raises(AtsClientError, match="teamtailor_invalid_rss"):
        fetch("teamtailor", "acme", RssBombClient(text_value=bomb))


def test_workable_null_title_or_url_is_skipped():
    payload = {
        "jobs": [
            {"title": "MLOps", "url": None},
            {"title": None, "url": "https://apply.workable.com/acme/j/CD"},
            {"title": "Analyst", "url": "https://apply.workable.com/acme/j/EF"},
        ]
    }
    out = fetch("workable", "acme", FakeClient(payload))
    assert [(p.title, p.apply_url) for p in out] == [("Analyst", "https://apply.workable.com/acme/j/EF")]


@pytest.mark.parametrize("link", ["/careersection/careers/jobdetail.ftl?job=42", "jobdetail.ftl?job=42"])
def test_taleo_resolves_links_against_explicit_listing_page(link):
    html = f'<a class="jobTitle-link" href="{link}">Developer</a>'
    out = fetch("taleo", "acme.taleo.net/careersection/careers/jobsearch.ftl", FakeClient(text_value=html))
    assert out[0].apply_url == "https://acme.taleo.net/careersection/careers/jobdetail.ftl?job=42"


def test_workable_merged_rows_fall_back_to_hidden_locations_only_when_all_are_hidden():
    job = {"title": "Support Specialist", "url": "https://apply.workable.com/j/5678CD", "telecommuting": True}
    rows = [dict(job, locations=[{"country": country, "hidden": True}]) for country in ("Philippines", "Mexico")]
    posting, = fetch("workable", "acme", FakeClient({"jobs": rows}))
    assert posting.location == "Philippines; Mexico"


def test_workable_keeps_the_location_fields_of_every_merged_row():
    # Codex review of #197: rows that give their place in top-level fields must all count, not only the first.
    job = {"title": "Support Specialist", "url": "https://apply.workable.com/j/9012EF", "telecommuting": True}
    rows = [dict(job, country="United States"), dict(job, country="Spain")]
    posting, = fetch("workable", "acme", FakeClient({"jobs": rows}))
    assert posting.location == "United States; Spain"
    mixed = [dict(job, locations=[{"country": "India", "hidden": True}]), dict(job, country="Spain")]
    posting, = fetch("workable", "acme", FakeClient({"jobs": mixed}))
    assert posting.location == "Spain"
