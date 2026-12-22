import json

import httpx
import pytest
from toolkit_helpers import GH_BOARD, POSTING, offline

from ultron.core.models import AtsBoardSeed
from ultron.core.web_search.models import SearchHit, WebSearchResult
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit import evidence_cache, gather, gather_session, inspect
from ultron.toolkit.dossier import geo_excerpt, role_excerpt
from ultron.toolkit.mcp_output import compact_dossiers

SLUG = profiles.EXAMPLE_SLUG


@pytest.fixture(autouse=True)
def _profile(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)


def test_dossiers_show_late_posting_evidence():
    introduction = "We are a technology company with very few office-based roles. " + "Long overview. " * 220
    location = "Location: This role is home-based in EMEA."
    evidence = "You will own production LLM evaluation with RAG."
    text = f"{introduction}\n{location}\n{evidence}"
    assert location in geo_excerpt(text)
    assert "Candidates must reside in Germany." in geo_excerpt(
        "This is a remote role. Candidates must reside in Germany."
    )
    responsibility = "This role is responsible for " + "building products and " * 15 + "reporting."
    restriction = "Remote work is permitted only within Germany."
    assert geo_excerpt(f"{responsibility}\n{restriction}") == restriction
    profile = {"criteria": {"role_signal_terms": ["LLM evaluation", "RAG"]}}
    assert evidence in role_excerpt(text, detail=False, profile=profile)


@pytest.mark.parametrize("force_refresh", [False, True])
def test_detail_reuses_recent_gather_and_invalidates_confirmed_closure(monkeypatch, force_refresh):
    requests = []
    closed = False

    def fixture(request):
        requests.append(request.url)
        if closed:
            if request.url.path.startswith("/v1/boards/"):
                return httpx.Response(200, json={"jobs": []})
            return httpx.Response(410)
        board = json.loads(GH_BOARD)
        for job in board["jobs"]:
            job["content"] = "<p>Location: Fully remote within Spain.</p><p>You will build production ML.</p>"
        return httpx.Response(200, json=board)

    http_factory.set_test_overrides(transport=httpx.MockTransport(fixture),
                                    resolver=lambda _h, _p: ["93.184.216.34"],
                                    sleep=lambda _seconds: None, min_interval_per_host=0)
    monkeypatch.setattr("ultron.toolkit.search.SOURCES", [])
    monkeypatch.setattr("ultron.toolkit.search.local_feeds", list)
    seed = AtsBoardSeed(seed_id="greenhouse:acme", company="Acme", ats="greenhouse", board_identifier="acme")
    monkeypatch.setattr("ultron.toolkit.search.search_seeds", lambda _run: ([seed], 0, 1))
    gathered = gather.gather_candidates(SLUG, web_provider="none")
    url = gathered["dossiers"][0]["url"]
    initial_count = len(requests)
    result = inspect.inspect_jobs(SLUG, [url], detail=True)
    assert result["requests"] == 0
    assert result["cache_hits"] == 1
    assert result["dossiers"][0]["url"] == url
    assert len(requests) == initial_count
    refreshed = inspect.inspect_jobs(SLUG, [url], detail=True, refresh=True)
    assert refreshed["cache_hits"] == 0
    assert refreshed["requests"] == 1
    gather_session.save_gather_metadata(SLUG, gathered, [{**gathered["dossiers"][0], "status": "listed"}])
    listed = inspect.inspect_jobs(SLUG, [url], detail=True)
    assert listed["cache_hits"] == 0
    assert listed["requests"] == 1
    gather_session.save_gather_metadata(SLUG, gathered, gathered["dossiers"])
    with monkeypatch.context() as expired:
        expired.setattr(evidence_cache, "GATHER_EVIDENCE_SECONDS", -10)
        stale = inspect.inspect_jobs(SLUG, [url], detail=True)
    assert stale["cache_hits"] == 0
    assert stale["requests"] == 1
    closed = True
    closed_read = inspect.inspect_jobs(SLUG, [url], refresh=force_refresh, show_all=True)
    assert closed_read["status"] == {"closed": 1}
    after = inspect.inspect_jobs(SLUG, [url], detail=True)
    assert after["cache_hits"] == 0
    assert after["status"] == {"closed": 1}


def test_inspection_marks_spanish_archived_posting_closed():
    url = "https://job-boards.greenhouse.io/example/jobs/744000012345678"
    landing = (
        "<html><head><title>Ingeniero de Datos</title></head>"
        "<body><h1>Ingeniero de Datos</h1><h2>Este empleo ya no está disponible</h2>"
        "<p>Lo sentimos, este empleo ya no está disponible.</p>"
        "<p>Comparte este empleo, copia el enlace y abre la aplicación para compartirlo.</p>"
        "</body></html>"
    )

    def fixture(request):
        return httpx.Response(200, text=landing) if str(request.url) == url else httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(fixture),
                                    resolver=lambda _h, _p: ["93.184.216.34"],
                                    sleep=lambda _seconds: None, min_interval_per_host=0)

    result = inspect.inspect_jobs(SLUG, [url], show_all=True)

    assert result["status"] == {"closed": 1}


def test_greenhouse_gather_keeps_inline_salary_and_workplace_clauses(monkeypatch):
    board = json.loads(GH_BOARD)
    board["jobs"][0]["title"] = "Senior Machine Learning Engineer"
    board["jobs"][0]["content"] = (
        "<h2>The role</h2><p>Build and evaluate production AI systems.</p>"
        "<p>Location: <strong>Fully remote</strong> within Spain.</p>"
        "<p>In Spain, the base compensation range is EUR <span>85,478</span> "
        "- EUR <span>106,846</span>.</p>"
        "<script>Unused script content.</script>"
    )
    seed = AtsBoardSeed(seed_id="greenhouse:acme", company="Acme", ats="greenhouse", board_identifier="acme")
    http_factory.set_test_overrides(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=board)),
                                    resolver=lambda _h, _p: ["93.184.216.34"],
                                    sleep=lambda _seconds: None, min_interval_per_host=0)
    monkeypatch.setattr("ultron.toolkit.search.search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr("ultron.toolkit.search.SOURCES", [])
    monkeypatch.setattr("ultron.toolkit.search.local_feeds", list)

    result = gather.gather_candidates(SLUG, web_provider="none")

    posting = next(row for row in result["dossiers"] if row["url"] == POSTING)
    assert posting["salary"] == "EUR 85478-106846 annual"
    assert "Location: Fully remote within Spain." in posting["geo_excerpt"]
    assert "Unused script content" not in posting["role_excerpt"]


def test_gather_keeps_review_slots_for_distinct_employers(monkeypatch):
    boards = {
        "large": {"jobs": [
            {"id": 100 + i, "title": f"Senior Machine Learning Engineer - {city}, Spain",
             "location": {"name": "Remote"}, "content": "<p>Build production ML and RAG systems.</p>"}
            for i, city in enumerate(("Vigo", "Madrid", "Barcelona", "Bilbao", "Valencia", "Alicante"))
        ]},
        "small": {"jobs": [
            {"id": 201, "title": "ML Engineer", "location": {"name": "Spain (Remote)"},
             "content": "<p>Build production ML and RAG systems.</p>"}
        ]},
    }

    def fixture(request):
        return httpx.Response(200, json=boards[request.url.path.split("/")[3]])

    http_factory.set_test_overrides(transport=httpx.MockTransport(fixture),
                                    resolver=lambda _h, _p: ["93.184.216.34"],
                                    sleep=lambda _seconds: None, min_interval_per_host=0)
    seeds = [AtsBoardSeed(seed_id=f"greenhouse:{name}", company=name, ats="greenhouse", board_identifier=name)
             for name in boards]
    monkeypatch.setattr("ultron.toolkit.search.search_seeds", lambda _run: (seeds, 0, len(seeds)))
    monkeypatch.setattr("ultron.toolkit.search.SOURCES", [])
    monkeypatch.setattr("ultron.toolkit.search.local_feeds", list)

    gathered = gather.gather_candidates(SLUG, web_provider="none", limit=4)

    assert gathered["returned"] == 4
    assert {row["company"] for row in gathered["dossiers"]} == {"large", "small"}
    assert gathered["inspected"]["ranked"] == 7


def test_gather_reads_direct_employer_join_posting(monkeypatch):
    employer_url = "https://join.example.org/senior-ai-engineer"
    hits = (
        SearchHit("Senior AI Engineer", employer_url, "Apply for this role", "query", "ddg"),
        SearchHit("Careers", "https://join.example.org/", "", "query", "ddg"),
        SearchHit("Company news", "https://join.example.org/news/new-office", "", "query", "ddg"),
    )
    requested = []

    def fixture(request):
        requested.append(str(request.url))
        job = {
            "@type": "JobPosting",
            "title": "Senior AI Engineer",
            "description": "Build production AI systems. Fully remote from Spain.",
            "hiringOrganization": {"@type": "Organization", "name": "Example AI"},
            "jobLocationType": "TELECOMMUTE",
        }
        html = (
            f'<script type="application/ld+json">{json.dumps(job)}</script>'
            '<main><h1>Senior AI Engineer</h1>'
            '<p>Build and evaluate production AI systems. We hire fully remotely from Spain.</p>'
            '<p>Own design, deployment and reliability of customer-facing applications. '
            'Work with engineers and researchers to improve model quality in production.</p>'
            '<a href="/senior-ai-engineer/apply">Apply for this role</a></main>'
        )
        return httpx.Response(200, text=html, headers={"Content-Type": "text/html"})

    http_factory.set_test_overrides(transport=httpx.MockTransport(fixture),
                                    resolver=lambda _h, _p: ["93.184.216.34"],
                                    sleep=lambda _seconds: None, min_interval_per_host=0)
    monkeypatch.setattr(gather, "search_web",
                        lambda *_args, **_kwargs: WebSearchResult("ok", "ddg", len(hits), 1, hits))
    monkeypatch.setattr("ultron.toolkit.search.search_seeds", lambda _run: ([], 0, 0))
    monkeypatch.setattr("ultron.toolkit.search.SOURCES", [])
    monkeypatch.setattr("ultron.toolkit.search.local_feeds", list)

    result = gather.gather_candidates(SLUG, web_provider="ddg")

    assert requested == [employer_url]
    assert [(row["url"], row["status"]) for row in result["dossiers"]] == [(employer_url, "open")]


def test_noisy_web_hits_trigger_fallback(monkeypatch):
    hit = SearchHit("Job", "https://en.wikipedia.org/wiki/Job", "", "query", "ddg")
    monkeypatch.setattr(gather, "search_web",
                        lambda *_args, **_kwargs: WebSearchResult("ok", "ddg", 1, 1, (hit,)))
    monkeypatch.setattr("ultron.toolkit.search.search_seeds", lambda _run: ([], 0, 0))
    monkeypatch.setattr("ultron.toolkit.search.SOURCES", [])
    monkeypatch.setattr("ultron.toolkit.search.local_feeds", list)
    result = gather.gather_candidates(SLUG, web_provider="ddg")
    assert result["web_search"]["unique_urls"] == 1
    assert result["web_search"]["usable_candidates"] == 0
    assert result["web_search"]["fallback_to_agent_web_search"] is True


def test_mcp_reports_shortened_evidence_even_when_all_rows_fit():
    rows = [{"id": str(i), "url": POSTING, "geo_excerpt": "g" * 350, "role_excerpt": "r" * 2500} for i in range(20)]
    result = compact_dossiers({"returned": len(rows), "dossiers": rows})
    assert result["returned"] == len(rows)
    assert result["evidence_shortened"] is True
    assert not result.get("truncated")


def test_requested_cache_hits_precede_board_expansions(monkeypatch):
    def posting(key, via):
        return {"id": key, "url": f"https://jobs.example/{key}", "status": "open", "title": key, "via": via}

    cached = posting("asked", "gather_cache")
    expansions = [posting("sibling", "same_board"), posting("asked", "same_board")]

    class Session:
        def __init__(self, *_args, **_kwargs):
            self.resolutions = {}

        def inspect(self, _targets, _companies):
            return inspect.InspectionBatch(expansions, [], [], 1)

    monkeypatch.setattr(inspect, "cached_detail", lambda *_args: ([cached], []))
    monkeypatch.setattr(inspect, "InspectionSession", Session)
    result = inspect.inspect_jobs(SLUG, [cached["url"]], detail=True)
    assert [row["id"] for row in result["dossiers"]] == ["asked", "sibling"]
    assert result["dossiers"][0]["via"] == "gather_cache"
    assert result["cache_hits"] == 1


def test_cache_hit_replaced_by_explicit_read_is_not_counted(monkeypatch):
    cached = {"id": "asked", "url": "https://jobs.example/a", "status": "listed", "title": "a", "via": "gather_cache"}
    read = {"id": "asked", "url": "https://jobs.example/a?alias", "status": "open", "title": "a"}

    class Session:
        def __init__(self, *_args, **_kwargs):
            self.resolutions = {}

        def inspect(self, _targets, _companies):
            return inspect.InspectionBatch([read], [], [], 1)

    monkeypatch.setattr(inspect, "cached_detail", lambda *_args: ([cached], [(read["url"], "")]))
    monkeypatch.setattr(inspect, "InspectionSession", Session)
    result = inspect.inspect_jobs(SLUG, [cached["url"], read["url"]], detail=True)
    assert [row["url"] for row in result["dossiers"]] == [read["url"]]
    assert result["cache_hits"] == 0
