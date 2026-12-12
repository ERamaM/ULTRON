"""Quick search can inspect nonstandard employer details without displacing normal hits."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
from toolkit_helpers import EMPLOYER_PAGE, offline

from ultron.core.ranker.lexical import LexicalRanker
from ultron.core.web_search.models import SearchHit, WebSearchResult
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit import gather, gather_links
from ultron.toolkit.inspect import cached_postings
from ultron.toolkit.search import SourceDiscovery

HOST = "https://studio.example.org"
TITLE = "Senior ML Engineer"
DETAIL = HOST + "/work/senior-ml-engineer-12345"
DIRECT = HOST + "/jobs/12345"
ROLE = "senior ML engineer jobs"


def _hit(url, title=TITLE, snippet="", query=ROLE):
    return SearchHit(title, url, snippet, query, "searxng")


def _web(*hits):
    return WebSearchResult("ok", "searxng", len(hits), 1, hits)


def _plan(*hits, limit=112):
    opened, pool = gather._candidate_pool([], _web(*hits), {})
    assert not opened
    return gather_links.target_plan(pool, LexicalRanker({}, query=ROLE), limit, {})


@pytest.mark.parametrize(("path", "title"), [
    ("/karriere/offene-stellen/8420-DE-05", "Leiter Produktion"),
    ("/pt/vagas/12345", "Analista de crédito"),
    ("/fr/emplois/9876.html", "Assistant Dentaire"),
    ("/es/vacantes/4829", "Auxiliar de enfermería"),
    ("/positions-ouvertes/ingenieur-procedes-32877", "Ingénieur procédés"),
    ("/quality/quality-control-technician/RQ98245", "Quality Control Technician"),
    ("/recrutement/controleur-de-gestion", "Contrôleur de gestion"),
    ("/publications/operations-manager-melbourne", "Operations Manager"),
    ("/?gh_jid=836744", TITLE),
    ("/vacancy?positionid=RN733", "Clinical Nurse"),
    ("/open/requisition/3952-A3D97", "Quality Engineer"),
    ("/open/LM-215", "Mechanical Designer"),
    ("/?job_id=TR9108&utm_campaign=x", "Transport Planner"),
])
def test_local_paths_and_corroborating_result_titles_reach_inspection(path, title):
    [row] = _plan(_hit(HOST + path, title, snippet="Apply now", query=f'"{title}"'))
    assert row["kind"] == "employer_page" and row["status"] == "unread"
    assert row["title"] == title and row["target"].startswith(HOST)


@pytest.mark.parametrize("path", [
    "", "/en/", "/#only", "/?id=67234", "/?job_id=all", "/?job_id=1&job_id=2",
    "/?gh_jid=123456&redirect=other", "/?req_id=34567&token=abc", "/?gh_jid=12%20x",
    "/?gh_jid=12345#result", "/course/senior-ml-engineer-12345", "/event/senior-ml-engineer",
    "/ko/team/senior-ml-engineer-12345", "/blog/senior-ml-engineer-12345",
    "/salaries/senior-ml-engineer-33244", "/de/karriere", "/es/vacantes/todas", "/empleos/buscar",
    "/news/emplois/12345", "/login/senior-ml-engineer-1234", "/vagas/12345.pdf",
    "/news?job_id=45234", "/apply?gh_jid=ABC", "/s/senior-ml-engineer?go=other",
    "/job-fair/senior-ml-engineer-12345", "/search?gh_jid=98765",
])
def test_title_alone_cannot_turn_other_pages_into_postings(path):
    assert not _plan(_hit(HOST + path))


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/profiles/senior-ml-engineer-4478",
    "https://www.indeed.com/senior-ml-engineer-4478",
    "https://en.wikipedia.org/wiki/senior-ml-engineer-4478",
    "https://127.0.0.1/senior-ml-engineer-4478",
    "https://internal.local/?job_id=83410",
    "https://foo:bar@studio.example.org/?job_id=83410",
    "http://studio.example.org/offene-stellen/86754",
    "https://www.spainjobs.io/es/empleos/t/senior-ml-engineer-47123",
])
def test_supplemental_results_cannot_override_a_denied_or_non_detail_url(url):
    assert not _plan(_hit(url))


def test_uncorroborated_slugs_and_navigation_stay_out():
    assert not _plan(
        _hit(HOST + "/about/our-people"),
        _hit(HOST + "/studio/senior-ml-engineer", "ML News", query="ML News"),
        _hit(HOST + "/studio/assistant-manager", "Assistant Manager", query="unrelated search"),
        _hit(HOST + "/studio/biomedical-scientist-12345", ""),
        _hit(HOST + "/studio/35", "Senior ML Engineer"),
        _hit(HOST + "/what-is/senior-ml-engineer", "Senior ML Engineer"),
        _hit(HOST + "/guide/senior-ml-engineer-2026", "Senior ML Engineer"),
        _hit(HOST + "/academic/418739", "Senior ML Engineer"),
        _hit(HOST + "/unknown/418739", "Senior ML Engineer"),
        _hit(HOST + "/unknown/2026", "Senior ML Engineer", "Apply now"),
    )


def test_discovery_uses_spare_slots_and_caps_extra_targets_per_site_and_overall():
    extras = [_hit(f"https://unit{site}.example.org/emplois/{4000 + i}") for site in range(10) for i in range(5)]
    prior = [_hit(DIRECT, "Other role"), _hit("https://jobs.lever.co/other/34", "Scientist")]
    plan = _plan(*extras, *prior)
    assert [r["target"] for r in plan[:2]] == [r["target"] for r in _plan(*prior)]
    assert 2 < len(plan) <= 14
    hosts = [urlsplit(r["target"]).hostname for r in plan[2:]]
    assert max(map(hosts.count, hosts)) <= 2
    assert _plan(*extras, *prior, limit=2) == _plan(*prior, limit=2)


@pytest.fixture
def search(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    monkeypatch.setattr(gather, "prepare_search", lambda: {"json_healthy": True})
    monkeypatch.setattr(gather, "discover_sources", lambda *args, **kwargs: SourceDiscovery([], [], {}, set()))

    def run(url, html, *, status=200):
        seen = []

        def fixture(request):
            seen.append(str(request.url))
            return httpx.Response(status, text=html)

        http_factory.set_test_overrides(
            transport=httpx.MockTransport(fixture), resolver=lambda _h, _p: ["93.184.216.34"],
            sleep=lambda _s: None, min_interval_per_host=0.0,
        )
        monkeypatch.setattr(gather, "search_web", lambda *a, **kw: _web(_hit(url)))
        return gather.gather_candidates(profiles.EXAMPLE_SLUG, web_provider="ddg_html"), seen

    return run


@pytest.mark.parametrize("url", [DETAIL, HOST + "/?gh_jid=345678", HOST + "/vacature/12345"])
def test_open_dossier_requires_a_real_read_and_is_cached(search, url):
    result, seen = search(url, EMPLOYER_PAGE)
    assert len(seen) == 1
    [job] = result["dossiers"]
    assert job["title"] == TITLE and job["status"] == "open"
    assert result["web_search"]["usable_candidates"] == 1
    assert job["id"] in cached_postings(profiles.EXAMPLE_SLUG)


@pytest.mark.parametrize(("page", "status"), [
    ("<h1>Senior ML Engineer</h1><p>" + "Day in the life of a team member. " * 22 + "</p>", 200),
    (EMPLOYER_PAGE.replace(TITLE, "Events Coordinator"), 200),
    (EMPLOYER_PAGE.replace(TITLE, "Senior Process Engineer"), 200),
    (EMPLOYER_PAGE, 404),
])
def test_unconfirmed_title_or_missing_posting_evidence_does_not_enter_the_cache(search, page, status):
    result, seen = search(DETAIL, page, status=status)
    assert seen == [DETAIL]
    assert not result["dossiers"] and not cached_postings(profiles.EXAMPLE_SLUG)
    assert result["web_search"]["fallback_to_agent_web_search"]


def test_two_requisitions_at_the_same_root_are_not_one_home_page():
    hits = [_hit(HOST + f"/?gh_jid={jid}") for jid in (23781, 23782, 23781)]
    plan = _plan(*hits)
    assert len({r["id"] for r in plan}) == 2
    assert {r["target"] for r in plan} == {HOST + "?gh_jid=23781", HOST + "?gh_jid=23782"}


def test_only_spare_time_is_given_to_tentative_details(monkeypatch, search):
    pages = _web(_hit(DETAIL), _hit(DIRECT))
    monkeypatch.setattr(gather, "search_web", lambda *_a, **_kw: pages)
    seen = []

    def fixture(request):
        seen.append(str(request.url))
        return httpx.Response(200, text=EMPLOYER_PAGE)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(fixture), resolver=lambda _h, _p: ["93.184.216.34"],
        sleep=lambda _s: None, min_interval_per_host=0.0,
    )
    now = [gather.time.monotonic()]
    original = gather.InspectionSession.inspect

    def exhaust_time(self, entries):
        result = original(self, entries)
        now[0] += gather.TOTAL_SECONDS
        return result

    monkeypatch.setattr(gather.InspectionSession, "inspect", exhaust_time)
    monkeypatch.setattr(gather, "time", SimpleNamespace(monotonic=lambda: now[0]))
    result = gather.gather_candidates(profiles.EXAMPLE_SLUG, web_provider="ddg_html")
    assert seen == [DIRECT]
    assert result["inspected"]["attempted"] == 1
    assert len(result["dossiers"]) == 1


def test_id_is_preserved_on_a_localized_collection_with_a_language_field():
    location = HOST + "/es/vacantes/todas?positionid={}&lang=es"
    rows = _plan(*(_hit(location.format(jid)) for jid in (1234, 1235)))
    assert len({r["id"] for r in rows}) == 2
    assert all(not r.get("needs_confirmation") for r in rows)


def test_an_unread_watch_row_cannot_borrow_the_root_exception():
    url = HOST + "/?job_id=55001"
    watch = {"url": url, "source": "watch", "title": TITLE, "status": "unread", "id": "watch-id"}
    assert gather._candidate_pool([watch], _web(), {}) == ([], [])
    assert not gather._canonical({"url": url})


def test_tentative_evidence_cannot_change_existing_listing_priorities():
    local = [
        {"id": str(i), "url": url, "status": "listed", "source": "board", "title": TITLE, "company": ""}
        for i, url in enumerate([DIRECT, DETAIL])
    ]

    def first(web):
        _, pool = gather._candidate_pool([dict(row) for row in local], web, {})
        [winner] = gather_links.target_plan(pool, LexicalRanker({}, query="robotics"), 1, {})
        return winner["target"]

    assert first(_web()) == DIRECT
    assert first(_web(_hit(DETAIL, snippet="robotics"))) == DIRECT


@pytest.mark.parametrize("extra", [
    "Terms and conditions apply.", "Posted: 2026-01-01</p><p>Location: Madrid",
])
def test_incidental_language_or_an_event_date_cannot_confirm_a_job(search, extra):
    article = f"<h1>{TITLE}</h1><p>" + "Day in the life of a team member. " * 22 + f"</p><p>{extra}</p>"
    result, seen = search(DETAIL, article)
    assert seen == [DETAIL]
    assert not result["dossiers"] and not cached_postings(profiles.EXAMPLE_SLUG)
