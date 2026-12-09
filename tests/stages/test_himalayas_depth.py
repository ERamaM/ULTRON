"""Himalayas is read deeper than the other role APIs: more terms, more pages, within a bounded request count."""

from __future__ import annotations

import httpx
import pytest

from ultron.core.feeds.role_search import HIMALAYAS_PAGE_SIZE, SOURCES
from ultron.infra.net import HttpClient
from ultron.stages import request_limits, role_feeds

HIMALAYAS = next(source for source in SOURCES if source.name == "himalayas")
REMOTIVE = next(source for source in SOURCES if source.name == "remotive")
BUNDLED = {"himalayas.app": (20, 60.0, 60.0)}
FINANCE = {"criteria": {
    "target_titles": ["Finance Manager", "Financial Controller", "Senior FP&A Analyst", "FP&A Manager",
                      "Accounting Manager", "Senior Financial Analyst", "Finance Business Partner"],
    "role_focus_terms": ["finance manager", "head of finance"],
}}


def _job(term: str, page: int, i: int) -> dict:
    slug = f"{term.replace(' ', '-').lower()}-{page}-{i}"
    return {"title": f"{term} {i}", "companyName": f"Co {slug}", "locationRestrictions": ["Spain"],
            "applicationLink": f"https://jobs.example.com/{slug}",
            "guid": f"https://himalayas.app/companies/co/jobs/{slug}"}


def _payload(term: str, page: int, total: int) -> dict:
    offset = (page - 1) * HIMALAYAS_PAGE_SIZE
    count = max(0, min(HIMALAYAS_PAGE_SIZE, total - offset))
    return {"offset": offset, "limit": HIMALAYAS_PAGE_SIZE, "totalCount": total,
            "jobs": [_job(term, page, i) for i in range(count)]}


def _client(asked: list[httpx.URL], totals: dict[str, int], *, gate=None, fail: set[str] = frozenset()):
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        term, page = request.url.params["q"], int(request.url.params["page"])
        if term in fail:
            return httpx.Response(500)
        return httpx.Response(200, json=_payload(term, page, totals.get(term, 0)))
    return HttpClient(max_requests=100, max_requests_per_host=100, transport=httpx.MockTransport(handler),
                      resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
                      request_gate=gate)


def _pages(asked: list[httpx.URL]) -> list[tuple[str, int]]:
    return [(url.params["q"], int(url.params["page"])) for url in asked]


def test_role_terms_are_titles_then_focus_terms_without_seniority_and_unique():
    assert role_feeds.role_query_terms(FINANCE) == [
        "Finance Manager", "Financial Controller", "FP&A Analyst", "FP&A Manager", "Accounting Manager",
        "Financial Analyst"]
    focus_only = {"criteria": {"role_focus_terms": ["Senior Controller", "controller", "Head of FP&A"]}}
    assert role_feeds.role_query_terms(focus_only) == ["Controller", "FP&A"]
    assert role_feeds.role_query_terms(FINANCE, "  Senior Treasury Analyst ") == ["Treasury Analyst"]
    assert role_feeds.role_query_terms({}) == []


def test_only_himalayas_takes_six_terms_and_three_pages():
    assert (HIMALAYAS.max_terms, HIMALAYAS.max_pages, HIMALAYAS.max_requests) == (6, 3, 15)
    assert all((s.max_terms, s.max_pages) == (3, 1) for s in SOURCES if s.name != "himalayas")
    assert "page=2" in HIMALAYAS.build("Finance Manager", "spain", 2).url


def test_pages_are_read_breadth_first_while_full():
    asked: list[httpx.URL] = []
    totals = {"Finance Manager": 48, "Financial Controller": 20, "FP&A Analyst": 7}
    terms = ["Finance Manager", "Financial Controller", "FP&A Analyst"]
    with _client(asked, totals) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, terms, client, 5, country="spain")
    # A full page whose totalCount reaches further is followed; a page ending the total is not (20 of 20).
    assert _pages(asked) == [("Finance Manager", 1), ("Financial Controller", 1), ("FP&A Analyst", 1),
                             ("Finance Manager", 2), ("Finance Manager", 3)]
    assert all(url.params["country"] == "spain" for url in asked)
    assert status == {"status": "ok"} and len(rows) == 48 + 20 + 7
    assert all(row["listing_url"].startswith("https://himalayas.app/") for row in rows)  # the credit stays
    assert rows[0]["url"] == "https://jobs.example.com/finance-manager-1-0"  # applicationLink unchanged


def test_the_request_bound_cuts_the_deepest_pages_first():
    asked: list[httpx.URL] = []
    terms = [f"Role {i}" for i in range(8)]
    with _client(asked, dict.fromkeys(terms, 500)) as client:
        role_feeds.role_source_rows(HIMALAYAS, terms, client, 5)
    pages = _pages(asked)
    assert len(pages) == HIMALAYAS.max_requests == 15
    assert {term for term, _ in pages} == set(terms[:6])  # only the first max_terms terms
    assert [page for _, page in pages] == [1] * 6 + [2] * 6 + [3] * 3
    assert max(page for _, page in pages) <= HIMALAYAS.max_pages


def test_other_sources_stay_at_one_page_of_three_terms():
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json={"jobs": []})
    client = HttpClient(max_requests=50, max_requests_per_host=50, transport=httpx.MockTransport(handler),
                        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0)
    with client:
        role_feeds.role_source_rows(REMOTIVE, role_feeds.role_query_terms(FINANCE), client, 5)
    assert len(asked) == 3


def test_cached_pages_keep_their_more_flag_and_send_nothing():
    asked: list[httpx.URL] = []
    with _client(asked, {"Finance Manager": 30}) as client:
        first = role_feeds.role_source_rows(HIMALAYAS, ["Finance Manager"], client, 5)
        second = role_feeds.role_source_rows(HIMALAYAS, ["Finance Manager"], client, 5)
    assert _pages(asked) == [("Finance Manager", 1), ("Finance Manager", 2)]
    assert second == ({"status": "cached"}, first[1]) and len(first[1]) == 30


def test_a_rate_limit_stops_the_walk_and_keeps_the_pages_read(monkeypatch):
    monkeypatch.setattr(request_limits, "REQUEST_LIMITS", BUNDLED)
    asked: list[httpx.URL] = []
    terms = [f"Role {i}" for i in range(6)]
    with _client(asked, dict.fromkeys([*terms, "Role 9"], 60), gate=request_limits.charge_api_request) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, terms, client, 5)
        assert len(asked) == 15 and status == {"status": "ok"}
        # Another search within the minute: the 15 pages come from the cache and the five free requests go to the
        # pages not read yet, then the limit refuses the rest without sending them.
        status, more_rows = role_feeds.role_source_rows(HIMALAYAS, [*terms[3:], "Role 9"], client, 5)
    assert len(asked) == 20
    assert status == {"status": "partial", "error": role_feeds.RATE_LIMITED}
    assert len(rows) == 15 * HIMALAYAS_PAGE_SIZE and more_rows


def test_a_failing_term_does_not_stop_the_others():
    asked: list[httpx.URL] = []
    with _client(asked, {"Finance Manager": 25}, fail={"Controller"}) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Controller", "Finance Manager"], client, 5)
    assert status["status"] == "partial" and status["error"] == "HttpError"
    assert len(rows) == 25 and ("Controller", 2) not in _pages(asked)


@pytest.mark.parametrize(("payload", "expected"), [
    ({"offset": 0, "totalCount": 48, "jobs": [{}] * 20}, True),
    ({"offset": 20, "totalCount": 40, "jobs": [{}] * 20}, False),
    ({"offset": 0, "totalCount": 48, "jobs": [{}] * 19}, False),
    ({"jobs": [{}] * 20}, True),  # a full page without counts may have a next one
    ([{}] * 20, False),
    ({"offset": "0", "totalCount": 48, "jobs": [{}] * 20}, True),
])
def test_more_pages_follow_only_a_full_page_short_of_the_total(payload, expected):
    assert HIMALAYAS.more(payload) is expected


def test_a_cache_entry_without_a_more_flag_reads_as_the_last_page(tmp_path):
    path = tmp_path / "page.json"
    path.write_text('{"fetched_at": 9e18, "rows": [{"title": "x"}]}', encoding="utf-8")
    assert role_feeds._fresh(path, 1.0) == {"rows": [{"title": "x"}], "more": False}
    path.write_text('["not", "a", "page"]', encoding="utf-8")
    assert role_feeds._fresh(path, 1.0) is None


def _transport(asked: list[httpx.URL], totals: dict[str, int], status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json=_payload(request.url.params["q"], int(request.url.params["page"]),
                                                 totals.get(request.url.params["q"], 0)))
    return httpx.MockTransport(handler)


@pytest.mark.parametrize(("preset", "sent"), [("deep", 15), ("fast", 8)])
def test_a_run_client_budget_cuts_the_walk_without_an_error(preset, sent):
    from ultron.core import presets
    from ultron.stages import http_factory

    asked: list[httpx.URL] = []
    terms = [f"Role {i}" for i in range(6)]
    client = http_factory.client_for_run({"settings": presets.resolve(preset)},
                                         transport=_transport(asked, dict.fromkeys(terms, 100)),
                                         resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None,
                                         min_interval_per_host=0.0)
    with client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, terms, client, 5)
    assert len(asked) == sent and status == {"status": "ok"} and len(rows) == sent * HIMALAYAS_PAGE_SIZE


def test_a_spent_client_budget_before_any_page_is_reported():
    asked: list[httpx.URL] = []
    client = HttpClient(max_requests=0, max_requests_per_host=5, transport=_transport(asked, {}),
                        resolver=lambda h, p: ["93.184.216.34"],
                        sleep=lambda s: None, min_interval_per_host=0.0)
    with client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Role 0", "Role 1"], client, 5)
    assert asked == [] and rows == []
    assert status == {"status": "failed", "error": "RequestBudgetExceeded"}


def test_a_429_from_himalayas_ends_the_walk():
    asked: list[httpx.URL] = []
    client = HttpClient(max_requests=50, max_requests_per_host=50, transport=_transport(asked, {}, status=429),
                        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0)
    with client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, [f"Role {i}" for i in range(6)], client, 5)
    assert {url.params["q"] for url in asked} == {"Role 0"}  # retries of the first page only
    assert rows == [] and status["status"] == "failed"
