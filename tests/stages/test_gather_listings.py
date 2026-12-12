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
from ultron.toolkit import gather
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


def _api(*roles, pages=()):
    requests = []

    def respond(request):
        url = request.url
        requests.append(url)
        if url.host == "himalayas.app" and url.path == "/jobs/api/search":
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
    monkeypatch.setattr(evidence_cache, "GATHER_EVIDENCE_SECONDS", 0)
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


def test_previously_resolved_listing_uses_the_employer_route():
    from ultron.stages.role_feeds import remember_resolutions

    remember_resolutions({LINK: EMPLOYER})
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
    monkeypatch.setattr(evidence_cache, "valid_through_expired", lambda deadline: bool(deadline))
    result = save_shortlist(SLUG, [{"id": item["id"], "verdict": "keep"}])
    assert result["run_id"] is None


def test_feed_and_board_copy_prefers_the_verified_board():
    from ultron.toolkit.feed_dossiers import Catalog, read_listing

    row = {"title": TITLE, "company_name": "Cedar", "description": BODY, "location": "Spain",
           "url": LINK, "listing_url": GUID, "full_description": True}
    profile = profiles.load_profile(SLUG)
    item = read_listing(row, "role_himalayas", profile, detail=False)
    assert item is not None
    catalog = Catalog([item], {})
    board = {"source_type": "ats_api", "identity_key": "board-posting",
             "job": {"company": "Cedar", "title": TITLE}}
    assert not catalog.eligible([board], [])
    assert catalog.eligible([{**board, "unverified_employer": True}], []) == [item]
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
