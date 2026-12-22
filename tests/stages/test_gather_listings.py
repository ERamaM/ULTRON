"""Quick can use complete, credited API postings in addition to its ordinary candidates."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from toolkit_helpers import EMPLOYER, EMPLOYER_PAGE, offline

from ultron.core.feeds.teaching_vacancies import HOST
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.storage import runs
from ultron.toolkit import feed_dossiers, gather
from ultron.toolkit.inspect import cached_postings, inspect_jobs
from ultron.toolkit.shortlist import save_shortlist

SLUG = profiles.EXAMPLE_SLUG
GUID = "https://himalayas.app/companies/cedar/jobs/senior-ml-engineer"
LINK = GUID + "?utm_source=api"
CATALOG = f"https://{HOST}/jobs/school-administrator"
TITLE = "Senior Machine Learning Engineer"
BODY = (
    "Build and test machine learning systems with the data science team. "
    "Develop production-grade language models using Python. "
    "Review the performance of our deployed systems and work with the engineering team. "
    "Lead the development of reproducible evaluation methods and mentor colleagues. "
    "The team works fully remotely from Spain or Portugal."
)


@pytest.fixture(autouse=True)
def _profile(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)


def _school_profile(place="England"):
    profile = profiles.load_profile(SLUG)
    profile["criteria"] = {
        "target_titles": ["School Administrator"], "role_focus_terms": ["School Administrator"],
        "seniority": {"required": False}, "remote_policy": {"required": "any"},
        "location_scope": {"preferred": [place]},
    }
    profile.pop("vocabulary_pack", None)
    profiles.save_profile(profile, force=True)


def _role(**updates):
    return {"title": TITLE, "companyName": "Cedar", "description": BODY, "locationRestrictions": ["Spain"],
            "guid": GUID, "applicationLink": LINK, **updates}


def _school(**updates):
    return {
        "@type": "JobPosting", "title": "School Administrator", "url": CATALOG,
        "hiringOrganization": {"name": "Field School"},
        "description": "<p>School administrator supporting staff and organising the school office. "
                       "You will answer enquiries, keep records and assist parents.</p>",
        "jobLocation": {"address": {"addressLocality": "York"}},
        "validThrough": (datetime.now(UTC) + timedelta(days=3)).date().isoformat(),
        **updates,
    }


def _api(*roles, pages=(), fail_later_terms=False):
    requests = []

    def respond(request):
        url = request.url
        requests.append(url)
        if url.host == "himalayas.app" and url.path == "/jobs/api/search":
            if fail_later_terms and sum(u.host == url.host and u.path == url.path for u in requests) > 1:
                return httpx.Response(500)
            return httpx.Response(200, json={"jobs": list(roles)})
        if url.host == HOST and url.path == "/api/v1/jobs.json":
            page = int(url.params.get("page", 1))
            payload = pages[page - 1]
            return httpx.Response(payload) if isinstance(payload, int) else httpx.Response(200, json=payload)
        if str(url) == EMPLOYER:
            return httpx.Response(200, text=EMPLOYER_PAGE)
        return httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(respond), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda delay: None, min_interval_per_host=0.0)
    return requests


def _gather(**options):
    return gather.gather_candidates(SLUG, web_provider="none", **options)


def test_quick_reuses_the_full_role_response_once_and_keeps_both_links():
    requests = _api(_role())
    result = _gather()
    assert result["returned"] == 1
    item, = result["dossiers"]
    assert item["status"] == "open" and item["source"] == "Himalayas"
    assert item["url"] == LINK and item["listing_url"] == GUID
    assert item["remote"] == "Remote" and "language models" in item["role_excerpt"]
    assert result["inspected"]["attempted"] == 0
    assert not [url for url in requests if url.host == "himalayas.app" and url.path.startswith("/companies/")]
    row = cached_postings(SLUG)[item["id"]]
    assert row["job"]["body_text"] == BODY and row["url"] == LINK
    assert row["listing_url"] == GUID
    detail = inspect_jobs(SLUG, [LINK], detail=True)
    assert detail["cache_hits"] == 1 and detail["requests"] == 0
    assert detail["dossiers"][0]["listing_url"] == GUID
    saved = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])
    assert saved["run_id"]
    found, = runs.read_jsonl(runs.run_dir(saved["run_id"]) / "judged_finds.jsonl")
    assert found["listing_url"] == GUID and found["apply_url"] == LINK


def test_catalog_is_scoped_and_vacancies_expire_before_review():
    _school_profile()
    requests = _api(pages=[{"data": [_school(), _school(url=CATALOG + "-expired", validThrough="2000-01-01"),
                                     _school(url=CATALOG + "-unrelated", title="Classroom Teacher")]}])
    result = _gather()
    item, = result["dossiers"]
    assert item["url"] == item["listing_url"] == CATALOG
    assert item["status"] == "open" and item["company"] == "Field School"
    assert "York" in item["location"] and "answer enquiries" in item["role_excerpt"]
    assert result["inspected"]["attempted"] == 0
    assert _gather()["dossiers"] == [item]
    assert [r.path for r in requests if r.host == HOST and r.path != "/robots.txt"] == ["/api/v1/jobs.json"]


def test_catalog_not_queried_outside_scope():
    _school_profile("Australia")
    requests = _api()
    assert not _gather()["dossiers"]
    assert not [r for r in requests if r.host == HOST]


def test_catalog_partial_results_survive_without_poisoning_the_cache():
    _school_profile()
    page = {"data": [_school()], "links": {"next": f"https://{HOST}/api/v1/jobs.json?page=2"}}
    requests = _api(pages=[page, 500])
    for _ in range(2):
        result = _gather()
        assert result["sources"]["teaching_vacancies"]["status"] == "partial"
        assert result["returned"] == 1
    assert sum(r.host == HOST and r.path == "/api/v1/jobs.json" and "page" not in r.params for r in requests) == 2


def test_direct_employer_has_priority_over_a_supplemental_listing():
    _api(_role(), _role(applicationLink=EMPLOYER, guid=GUID + "-external", companyName="Example Org"))
    full = _gather()
    assert [row["url"] for row in full["dossiers"]] == [EMPLOYER, LINK]
    assert _gather(limit=1)["dossiers"] == full["dossiers"][:1]


@pytest.mark.parametrize("changes", [
    {"description": "", "excerpt": BODY}, {"description": "A short preview."},
    {"guid": GUID + "-different"}, {"title": "Dental Assistant"},
    {"locationRestrictions": ["Australia"]},
    {"description": "This position has been filled. " + BODY},
])
def test_unqualified_role_rows_do_not_become_open_dossiers(changes):
    _api(_role(**changes))
    assert not _gather()["dossiers"]


def test_agent_cannot_turn_a_web_hit_into_a_trusted_feed_posting():
    _api()
    result = save_shortlist(SLUG, [{"url": LINK, "listing_url": GUID, "title": TITLE, "company": "Cedar",
                                    "source_type": "feed:role_himalayas", "full_description": True,
                                    "description": BODY, "verdict": "keep"}])
    assert result["run_id"] is None


@pytest.mark.parametrize("changes", [{"url": LINK + "-other"}, {"company": "Other Co"}, {"title": "Accountant"}])
def test_one_read_cannot_authorize_another_posting(changes):
    requests = _api(_role())
    item, = _gather()["dossiers"]
    before = len(requests)
    result = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep", **changes}])
    assert result["run_id"] is None
    assert len(requests) == before


def test_stale_evidence_does_not_authorize_an_aggregator_listing(monkeypatch):
    from ultron.toolkit import evidence_cache

    requests = _api(_role())
    item, = _gather()["dossiers"]
    before = len(requests)
    monkeypatch.setattr(evidence_cache, "GATHER_EVIDENCE_SECONDS", -10)
    result = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])
    assert result["run_id"] is None
    assert len(requests) == before


def test_approved_catalog_link_and_credit_persist_when_saved_by_id():
    requests = _api(pages=[{"data": [_school()]}])
    _school_profile()
    item, = _gather()["dossiers"]
    before = len(requests)
    saved = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])
    row, = runs.read_jsonl(runs.run_dir(saved["run_id"]) / "judged_finds.jsonl")
    assert row["source_type"] == "feed:teaching_vacancies"
    assert row["listing_url"] == row["apply_url"] == CATALOG
    assert len(requests) == before


@pytest.mark.parametrize(("verdict", "new_only"), [("discard", False), ("keep", True)])
def test_prior_decisions_apply_to_full_feed_postings(verdict, new_only):
    _api(_role())
    item, = _gather()["dossiers"]
    assert save_shortlist(SLUG, [{"id": item["id"], "verdict": verdict}])["run_id"]
    follow = _gather(new_only=new_only)
    assert follow["inspected"]["skipped_memory"] == 1
    assert not follow["dossiers"]


@pytest.mark.parametrize("lookup", [LINK, GUID])
def test_previously_resolved_listing_uses_the_employer_route(lookup):
    from ultron.stages.role_feeds import remember_resolutions

    remember_resolutions({lookup: EMPLOYER})
    requests = _api(_role())
    item, = _gather()["dossiers"]
    assert item["company"] == "Example Org" and item["status"] == "open"
    assert item["url"] == EMPLOYER and item["listing_url"] == GUID
    assert EMPLOYER in {str(url) for url in requests}


def test_closed_duplicate_is_never_promoted_by_a_second_api_query():
    _api(_role(), _role(description="This position has been filled. " + BODY))
    result = _gather()
    assert result["inspected"]["feed_read"] == result["inspected"]["closed"] == 1
    assert not result["dossiers"]


def test_cached_catalog_deadline_is_checked_at_save(monkeypatch):
    from ultron.toolkit import evidence_cache

    _school_profile()
    _api(pages=[{"data": [_school()]}])
    item, = _gather()["dossiers"]
    monkeypatch.setattr(evidence_cache, "valid_through_expired", bool)
    result = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])
    assert result["run_id"] is None


def test_feed_and_board_copy_prefers_the_verified_board():
    from ultron.toolkit.feed_dossiers import Catalog, read_listing

    row = {"title": TITLE, "company_name": "Cedar", "description": BODY, "location": "Spain",
           "url": LINK, "listing_url": GUID, "full_description": True, "valid_through": ""}
    profile = profiles.load_profile(SLUG)
    item = read_listing(row, "role_himalayas", profile, detail=False)
    assert item is not None
    catalog = Catalog([item], {})
    board = {"source_type": "ats_api", "identity_key": "board-posting",
             "job": {"company": "Cedar", "title": TITLE}}
    other = {"id": "board-posting", "company": "Cedar", "title": TITLE, "location": "Remote - Spain",
             "status": "open"}
    assert not catalog.eligible([board], [other])
    assert catalog.eligible([{**board, "unverified_employer": True}], [other]) == [item]
    assert catalog.eligible([{**board, "status": "closed"}], []) == [item]
    assert catalog.eligible([{**board, "status": "listed"}], []) == [item]
    assert not catalog.eligible([], [{**item.dossier, "id": "employer"}])
    assert not catalog.eligible([], [{**item.dossier, "title": "Another title"}])
    assert read_listing(row, "role_other", profile, detail=False) is None
    assert read_listing({**row, "url": GUID + "?redirect_url=https://other.example/"},
                        "role_himalayas", profile, detail=False) is None


def test_catalog_depth_has_its_own_cache_key():
    from ultron.stages.feed_sources import quick_catalogs
    from ultron.stages.http_factory import client_for_run
    from ultron.stages.role_feeds import local_feed_rows
    from ultron.toolkit.inspect import run_context

    _school_profile()
    next_link = f"https://{HOST}/api/v1/jobs.json?page=2"
    _api(pages=[{"data": [_school()], "links": {"next": next_link}}, {"data": [_school(url=CATALOG + "-2")]}])
    run = run_context(SLUG, "balanced")
    profile = run["profile_snapshot"]
    assert not quick_catalogs(profile, 0)
    with client_for_run(run) as client:
        for cap, expected in ((1, "ok"), (2, "ok"), (1, "cached")):
            source, = quick_catalogs(profile, cap)
            status, rows = local_feed_rows(source, client, 5)
            assert status["status"] == expected
            assert len(rows) == cap and all(r["valid_through"] for r in rows)


@pytest.mark.parametrize("link", [
    "https://himalayas.app/jobs", "https://himalayas.app/companies/cedar/jobs/",
    "https://himalayas.app.example/companies/x/jobs/y", "https://himalayas.app/companies/x/jobs/y#other",
    "https://himalayas.app/companies/x/jobs/y\n", "http://himalayas.app/companies/x/jobs/y",
])
def test_credits_are_bound_to_matching_https_postings(link):
    from ultron.core.feeds.himalayas import same_job_links

    assert not same_job_links(link, link)
    assert not same_job_links(link, None)


@pytest.mark.parametrize("location", ["Australia", "Mexico"])
def test_complete_posting_checks_the_actual_applicant_country(location):
    profile = profiles.load_profile(SLUG)
    profile["criteria"] = {"target_titles": [TITLE], "role_focus_terms": [TITLE],
                           "remote_policy": {"required": "any"}, "location_scope": {"preferred": ["Mexico"]}}
    profiles.save_profile(profile, force=True)
    requests = _api(_role(locationRestrictions=[location],
                          description="Applicants must be based in Australia. Australia only. " + BODY[:235]))
    result = _gather()
    assert not result["dossiers"]
    assert result["inspected"]["attempted"] == 0
    assert not any(url.path.startswith("/companies/") for url in requests)


def test_overlapping_web_posting_keeps_its_review_position_and_evidence(monkeypatch):
    from ultron.core.web_search.models import SearchHit, WebSearchResult

    _school_profile()
    requests = _api(pages=[{"data": [_school()]}])
    web = WebSearchResult("ok", "ddg_html", 2, 1, (
        SearchHit("School Administrator", CATALOG, "", "q", "ddg_html"),
        SearchHit(TITLE, EMPLOYER, "", "q", "ddg_html"),
    ))
    monkeypatch.setattr(gather, "search_web", lambda *_a, **_kw: web)
    result = gather.gather_candidates(SLUG, web_provider="ddg_html", limit=1)
    item, = result["dossiers"]
    assert item["url"] == item["listing_url"] == CATALOG
    assert result["web_search"]["usable_candidates"] == 2
    assert not result["web_search"]["fallback_to_agent_web_search"]
    assert not [r for r in requests if r.host == HOST and r.path.startswith("/jobs/")]
    assert save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])["run_id"]


@pytest.mark.parametrize("include_projection", [True, False])
def test_long_feed_names_can_be_saved_by_id_or_as_actually_displayed(include_projection):
    _api(_role(companyName="Cedar " + "Acme " * 56, title=TITLE + " " + "Development " * 22))
    item, = _gather()["dossiers"]
    data = {"id": item["id"], "verdict": "keep"}
    if include_projection:
        data.update(title=item["title"], company=item["company"])
    assert save_shortlist(SLUG, [data])["run_id"]


@pytest.mark.parametrize("value", [1_700_000_000, "1700000000", "2024-01-01T00:00:00Z"])
def test_role_api_expiry_prevents_an_open_posting_without_a_page_visit(value):
    requests = _api(_role(expiryDate=value))
    result = _gather()
    assert not result["dossiers"]
    assert result["inspected"]["closed"] == 1
    assert not any(url.path.startswith("/companies/") for url in requests)


def test_api_keeps_exact_deadline_and_checks_it_again_before_save(monkeypatch):
    from ultron.core.extractors.jsonld import valid_through_expired
    from ultron.toolkit import evidence_cache

    future = (datetime.now(UTC) + timedelta(days=2)).replace(hour=11, minute=31, second=21, microsecond=0)
    _api(_role(expiryDate=int(future.timestamp())))
    item, = _gather()["dossiers"]
    deadline = cached_postings(SLUG)[item["id"]]["feed_valid_through"]
    assert datetime.fromisoformat(deadline) == future
    monkeypatch.setattr(evidence_cache, "valid_through_expired", lambda s: valid_through_expired(s, now=future))
    result = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])
    assert result["run_id"] is None


def test_a_legacy_response_that_discarded_deadlines_has_no_full_listing_authority(monkeypatch):
    from ultron.core.feeds.role_search import SOURCES
    from ultron.stages import role_feeds

    requests = _api()
    source = next(s for s in SOURCES if s.name == "himalayas")
    row, = source.parse({"jobs": [_role(expiryDate=1_700_000_000)]})
    row.pop("valid_through", None)
    monkeypatch.setattr(role_feeds, "_fresh", lambda path, _ttl: [row] if path.name.startswith("himalayas-") else [])
    result = _gather()
    assert not result["dossiers"]
    assert not any(r.path == "/jobs/api/search" for r in requests)


def test_same_identity_closure_beats_another_query_spelling():
    _school_profile()
    _api(pages=[{"data": [_school(url=CATALOG + "?a="), _school(url=CATALOG + "?a", validThrough="2000-01-01")]}])
    result = _gather()
    assert not result["dossiers"]
    assert result["inspected"]["closed"] == 1


def test_expired_phase_does_not_read_cached_postings(monkeypatch):
    _api(_role())
    assert _gather()["returned"] == 1
    monkeypatch.setattr(feed_dossiers, "read_listing", lambda *_a, **_kw: pytest.fail("read beyond deadline"))
    monkeypatch.setattr(gather, "DISCOVERY_SECONDS", 0)
    status = _gather()["sources"]["himalayas"]
    assert status["status"] == "partial" and status["listing_timeout"] is True


def test_overlapping_role_api_responses_read_one_copy(monkeypatch):
    seen = []
    read = feed_dossiers.read_listing

    def counted(*args, **kwargs):
        seen.append(args[1])
        return read(*args, **kwargs)

    monkeypatch.setattr(feed_dossiers, "read_listing", counted)
    _api(_role(), _role())
    assert _gather()["returned"] == 1
    assert seen == ["role_himalayas"]


@pytest.mark.parametrize("role", [True, False])
def test_truncated_text_is_never_presented_as_a_full_reading(role):
    text = "Detailed duties. " * 1820 + "Applicants must be based in Australia."
    if role:
        _api(_role(description=text))
    else:
        _school_profile()
        _api(pages=[{"data": [_school(description=text)]}])
    assert not _gather()["dossiers"]


def test_a_non_date_is_not_treated_as_an_expiry_or_a_publication():
    _api(_role(expiryDate="not supplied", pubDate="not supplied"))
    item, = _gather()["dossiers"]
    assert item["status"] == "open" and not item.get("posted")


def test_local_pages_keep_links_evidence_and_rank_without_new_requests(capsys, monkeypatch):
    from toolkit_helpers import cli

    from ultron.toolkit.gather_session import gather_metadata_path

    requests = _api(*(_role(companyName=f"Cedar {i}", guid=f"{GUID}-{i}",
                            applicationLink=f"{GUID}-{i}?utm_source=api") for i in range(5)))
    control = _gather()["dossiers"]
    assert len(control) == 5
    args = ("gather", "--profile", SLUG, "--limit", "2")
    first = cli(capsys, *args, "--web-provider", "none", "--new-search")
    assert first["inspected"]["candidate_limit_omitted"] == 3
    before = requests.copy()
    monkeypatch.setattr(gather, "prepare_search", lambda: pytest.fail("unexpected provider startup"))
    pages = [cli(capsys, *args, "--more") for _ in range(3)]
    assert [page["pending_open"] for page in pages] == [1, 0, 0]
    assert all(page["requests"] == 0 and page["search_budget"] == first["search_budget"] for page in pages)
    delivered = first["dossiers"] + [d for page in pages for d in page["dossiers"]]
    assert delivered == control
    for d in delivered:
        result = inspect_jobs(SLUG, [d["url"]], detail=True)
        assert result["cache_hits"] == 1 and result["dossiers"][0]["listing_url"] == d["listing_url"]
    assert requests == before
    meta = gather_metadata_path(SLUG).read_text(encoding="utf-8")
    assert not any(d["id"] in meta or d["url"] in meta for d in delivered)
    saved = save_shortlist(SLUG, [{"id": d["id"], "verdict": "keep"} for d in delivered])
    rows = runs.read_jsonl(runs.run_dir(saved["run_id"]) / "judged_finds.jsonl")
    assert {(r["listing_url"], r["apply_url"]) for r in rows} == {(d["listing_url"], d["url"]) for d in delivered}


@pytest.mark.parametrize("web_overlap", [True, False])
def test_one_confirmed_web_hit_cannot_hide_a_distinct_vacancy_in_its_own_catalog(monkeypatch, web_overlap, capsys):
    from toolkit_helpers import cli

    from ultron.core.web_search.models import SearchHit, WebSearchResult

    _school_profile()
    body = _school()["description"]
    requests = _api(pages=[{"data": [_school(description=body + "<p>Vacancy ID 29084.</p>"),
                                      _school(url=CATALOG + "-2", description=body + "<p>Vacancy ID 40287.</p>")]}])
    web = WebSearchResult("ok", "ddg_html", 1, 1, (SearchHit("School Administrator", CATALOG, "", "q", "ddg_html"),))
    if web_overlap:
        monkeypatch.setattr(gather, "search_web", lambda *_a, **_kw: web)
    args = ("gather", "--profile", SLUG)
    initial = cli(capsys, *args, "--web-provider", "ddg_html" if web_overlap else "none", "--new-search")
    original, = initial["dossiers"]
    assert original["url"] == original["listing_url"] == CATALOG
    before = requests.copy()
    continuation = cli(capsys, *args, "--more")
    other, = continuation["dossiers"]
    assert other["compare_with"]["id"] == original["id"]
    assert other["listing_url"] == CATALOG + "-2"
    assert requests == before and not continuation["requests"]


def test_a_changed_role_feed_reading_never_backs_a_comparison(capsys):
    from toolkit_helpers import cli

    _api(_role(), _role(description=BODY + " Updated vacancy reference 98765."),
         _role(description=BODY + " Vacancy reference 23003.", guid=GUID + "-2", applicationLink=GUID + "-2"))
    args = ("gather", "--profile", SLUG)
    first = cli(capsys, *args, "--web-provider", "none", "--new-search")
    assert len(first["dossiers"]) == 1
    assert not cli(capsys, *args, "--more")["dossiers"]


@pytest.mark.parametrize("role_api", [True, False])
def test_slow_second_response_keeps_the_first_complete_page(monkeypatch, role_api):
    from types import SimpleNamespace

    if role_api:
        host, link, key = "himalayas.app", LINK, "himalayas"
        requests = _api(_role(), fail_later_terms=True)
    else:
        _school_profile()
        host, link, key = HOST, CATALOG, "teaching_vacancies"
        page = {"data": [_school()], "links": {"next": f"https://{HOST}/api/v1/jobs.json?page=2"}}
        requests = _api(pages=[page, 500])

    def calls():
        return sum(r.host == host and "/api/" in r.path for r in requests)

    monkeypatch.setattr(feed_dossiers, "time", SimpleNamespace(monotonic=lambda: 0 if calls() < 2 else float("inf")))
    result = _gather()
    assert calls() >= 2
    assert [d["url"] for d in result["dossiers"]] == [link]
    assert result["inspected"]["attempted"] == 0
    assert result["sources"][key]["status"] == "partial"
    assert cached_postings(SLUG)[result["dossiers"][0]["id"]]["status"] == "open"


def test_a_revised_listing_after_timeout_cannot_reopen_an_earlier_version(monkeypatch):
    from types import SimpleNamespace

    _school_profile()
    other = _school(url=CATALOG + "-other", hiringOrganization={"name": "Other School"})
    first = {"data": [_school(url=CATALOG + "?a="), other],
             "links": {"next": f"https://{HOST}/api/v1/jobs.json?page=2"}}
    last = {"data": [other, _school(url=CATALOG + "?a", validThrough="2000-01-01")]}
    requests = _api(pages=[first, last])
    clock = SimpleNamespace(monotonic=lambda: float("inf") if any("page" in r.params for r in requests) else 0)
    monkeypatch.setattr(feed_dossiers, "time", clock)
    result = _gather()
    assert result["sources"]["teaching_vacancies"]["listing_timeout"] is True
    assert [r["url"] for r in result["dossiers"]] == [other["url"]]


@pytest.mark.parametrize("changes", [
    {"title": "Catering Assistant", "validThrough": "2000-01-01"},
    {"title": "", "validThrough": "2000-01-01"},
    {"description": "", "validThrough": "2000-01-01"},
    {"hiringOrganization": {}},
    {"description": "Incomplete text. " * 9000},
])
@pytest.mark.parametrize("first_bad", [True, False])
def test_an_unusable_revision_cannot_back_an_opening_in_another_page(changes, first_bad):
    _school_profile()
    bad = _school(url=CATALOG + "?a", **changes)
    good = _school(url=CATALOG + "?a=")
    early, late = (bad, good) if first_bad else (good, bad)
    _api(pages=[{"data": [early], "links": {"next": f"https://{HOST}/api/v1/jobs.json?page=2"}},
                {"data": [late]}])
    assert not _gather()["dossiers"]
    assert not _gather()["dossiers"]  # The same rule applies to cached pages read as one batch.


def test_unmatched_revision_of_a_role_opening_does_not_trigger_a_blind_detail_fallback():
    requested = _api(_role(), _role(title="Field Technician", expiryDate="2001-01-01"))
    result = _gather()
    assert not result["dossiers"]
    assert result["inspected"]["attempted"] == 0
    assert not [r for r in requested if r.path.startswith("/companies/")]


def test_listing_expiring_between_pages_cannot_survive_as_open_evidence(monkeypatch):
    from ultron.core.extractors import jsonld

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    instant = datetime(2033, 5, 6, 23, 59, 48, tzinfo=UTC)
    monkeypatch.setattr(jsonld, "datetime", Clock)
    pages = feed_dossiers.ListingPages("role_himalayas", profiles.load_profile(SLUG), detail=False, deadline=None)
    row = {"title": TITLE, "company_name": "Cedar", "description": BODY, "location": "Spain",
           "url": LINK, "listing_url": GUID, "full_description": True, "valid_through": instant.date().isoformat()}
    pages.accept([row])
    instant += timedelta(seconds=16)
    pages.accept([row.copy()])
    postings = pages.complete({})
    catalog = feed_dossiers.Catalog(postings, {})
    assert not catalog.eligible([], [])
    item, = catalog.by_identity.values()
    assert item.dossier["status"] == item.cache["status"] == "closed"
    assert item.cache["job"]["valid_through_expired"]
    assert not catalog.reuse([{"id": item.dossier["id"]}], [], [])


@pytest.mark.parametrize("redirect", [False, True])
def test_catalog_leaves_room_to_read_a_web_result_on_its_host(monkeypatch, redirect):
    from ultron.core.web_search.models import SearchHit, WebSearchResult
    from ultron.infra.vendor_budget import VendorBudget
    from ultron.toolkit import search

    _school_profile()
    monkeypatch.setattr(search, "SOURCES", ())
    monkeypatch.setattr(search, "local_feeds", list)
    monkeypatch.setattr(search, "quick_catalogs", lambda _profile, cap: [{
        "id": "teaching_vacancies", "parser": "teaching_vacancies", "quick_listings": True,
        "max_pages": min(8, cap), "url": f"https://{HOST}/api/v1/jobs.json",
    }])
    start = CATALOG + "-alternate" if redirect else CATALOG
    hit = SearchHit("School Administrator", start, "", "q", "ddg_html")
    web = WebSearchResult("ok", "ddg_html", 1, 1, (hit,))
    monkeypatch.setattr(gather, "search_web", lambda *_a, **_kw: web)
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == "/api/v1/jobs.json":
            page = len(calls)
            other = _school(title="Catering Assistant", url=f"{CATALOG}-other-{page}")
            return httpx.Response(200, json={"data": [other], "links": {
                "next": f"https://{HOST}/api/v1/jobs.json?page={page + 1}",
            }})
        if redirect and str(request.url) == start:
            return httpx.Response(302, headers={"location": CATALOG})
        return httpx.Response(200, text=EMPLOYER_PAGE.replace("Senior ML Engineer", "School Administrator"))

    http_factory.set_test_overrides(transport=httpx.MockTransport(respond), resolver=lambda *_: ["93.184.216.34"],
                                    sleep=lambda _: None, min_interval_per_host=0.0)
    web_calls = (["/jobs/school-administrator-alternate"] if redirect else []) + ["/jobs/school-administrator"]
    for pages in (6, 0):
        budget = VendorBudget(max_requests=120, max_requests_per_host=8)
        result = gather.gather_candidates(SLUG, web_provider="ddg_html", preset="fast", vendor_budget=budget)
        assert [r["url"] for r in result["dossiers"]] == [CATALOG]
        assert calls == ["/api/v1/jobs.json"] * pages + web_calls
        assert budget.host_requests[HOST] == pages + len(web_calls)
        calls.clear()
