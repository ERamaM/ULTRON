"""Himalayas takes more role terms than the other role APIs, one first-page request each, never a ``page``."""

from __future__ import annotations

import json

import httpx
import pytest

from ultron.core.feeds.role_search import SOURCES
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


def _payload(term: str, count: int = 3) -> dict:
    slug = term.replace(" ", "-").lower()
    return {"jobs": [{"title": f"{term} {i}", "companyName": f"Co {slug} {i}", "locationRestrictions": ["Spain"],
                      "applicationLink": f"https://jobs.example.com/{slug}-{i}",
                      "guid": f"https://himalayas.app/companies/co/jobs/{slug}-{i}"} for i in range(count)]}


def _client(asked: list[httpx.URL], *, status: int = 200, gate=None, fail: frozenset[str] = frozenset(),
            max_requests: int = 100, per_host: int = 100) -> HttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        term = request.url.params["q"]
        if status != 200:
            return httpx.Response(status)
        if term in fail:
            return httpx.Response(500)
        return httpx.Response(200, json=_payload(term))
    return HttpClient(max_requests=max_requests, max_requests_per_host=per_host,
                      transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None, min_interval_per_host=0.0, request_gate=gate)


def test_role_terms_are_titles_then_focus_terms_without_seniority_and_unique():
    assert role_feeds.role_query_terms(FINANCE) == [
        "Finance Manager", "Financial Controller", "FP&A Analyst", "FP&A Manager", "Accounting Manager",
        "Financial Analyst"]
    focus_only = {"criteria": {"role_focus_terms": ["Senior Controller", "controller", "Head of FP&A"]}}
    assert role_feeds.role_query_terms(focus_only) == ["Controller", "FP&A"]
    assert role_feeds.role_query_terms(FINANCE, "  Senior Treasury Analyst ") == ["Treasury Analyst"]
    assert role_feeds.role_query_terms({}) == []


def test_only_himalayas_takes_six_terms():
    assert HIMALAYAS.max_terms == 6
    assert all(s.max_terms == 3 for s in SOURCES if s.name != "himalayas")


def test_himalayas_asks_six_terms_once_each_and_never_a_page():
    asked: list[httpx.URL] = []
    with _client(asked) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, role_feeds.role_query_terms(FINANCE), client, 5,
                                                   country="spain")
    assert len(asked) == 6 and status == {"status": "ok"} and len(rows) == 18
    # Himalayas' robots.txt disallows ``/jobs*&page=``: no request carries a page parameter.
    assert all("page=" not in str(url) for url in asked)
    assert all(dict(url.params) == {"q": url.params["q"], "country": "spain", "ai_training": "hide"}
               for url in asked)
    assert all(row["listing_url"].startswith("https://himalayas.app/") for row in rows)  # the credit stays
    assert rows[0]["url"] == "https://jobs.example.com/finance-manager-0"  # applicationLink unchanged


def test_other_sources_stay_at_three_terms():
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json={"jobs": []})
    client = HttpClient(max_requests=50, max_requests_per_host=50, transport=httpx.MockTransport(handler),
                        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0)
    with client:
        role_feeds.role_source_rows(REMOTIVE, role_feeds.role_query_terms(FINANCE), client, 5)
    assert len(asked) == 3


def test_cached_answers_send_nothing():
    asked: list[httpx.URL] = []
    with _client(asked) as client:
        first = role_feeds.role_source_rows(HIMALAYAS, ["Finance Manager"], client, 5)
        second = role_feeds.role_source_rows(HIMALAYAS, ["Finance Manager"], client, 5)
    assert len(asked) == 1 and second == ({"status": "cached"}, first[1])


def test_a_cache_entry_with_a_more_flag_from_paging_reads_as_its_rows():
    key = f"{HIMALAYAS.build('Finance Manager', '').url}|Finance Manager"
    path = role_feeds._cache_path("himalayas", key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetched_at": 9e18, "rows": [{"title": "x"}], "more": True}), encoding="utf-8")
    assert role_feeds.cached_rows("himalayas", key, 1.0, list) == ([{"title": "x"}], "cached")


def test_the_local_limit_refuses_without_sending_and_serves_the_cache(monkeypatch):
    monkeypatch.setattr(request_limits, "REQUEST_LIMITS", BUNDLED)
    asked: list[httpx.URL] = []
    with _client(asked, gate=request_limits.charge_api_request) as client:
        for start in range(0, 18, 6):  # three searches of six new terms: 18 of the 20 a minute
            role_feeds.role_source_rows(HIMALAYAS, [f"Role {start + i}" for i in range(6)], client, 5)
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Role 0", "Role 1", "Role 18", "Role 19", "Role 20"],
                                                   client, 5)
    assert len(asked) == 20
    assert status == {"status": "partial", "error": role_feeds.RATE_LIMITED} and len(rows) == 4 * 3


def test_a_failing_term_does_not_stop_the_others():
    asked: list[httpx.URL] = []
    with _client(asked, fail=frozenset({"Controller"})) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Controller", "Finance Manager"], client, 5)
    assert status["status"] == "partial" and status["error"] == "HttpError" and len(rows) == 3


@pytest.mark.parametrize("preset", ["deep", "fast"])
def test_a_run_client_sends_all_six_terms(preset):
    from ultron.core import presets
    from ultron.stages import http_factory

    asked: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        return httpx.Response(200, json=_payload(request.url.params["q"]))
    client = http_factory.client_for_run({"settings": presets.resolve(preset)},
                                         transport=httpx.MockTransport(handler),
                                         resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None,
                                         min_interval_per_host=0.0)
    with client:
        status, _rows = role_feeds.role_source_rows(HIMALAYAS, [f"Role {i}" for i in range(8)], client, 5)
    assert len(asked) == 6 and status == {"status": "ok"}


def test_a_spent_client_budget_cuts_the_terms_without_an_error():
    asked: list[httpx.URL] = []
    with _client(asked, per_host=2) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, [f"Role {i}" for i in range(6)], client, 5)
    assert len(asked) == 2 and status == {"status": "ok"} and len(rows) == 6


def test_a_spent_client_budget_before_any_request_is_reported():
    asked: list[httpx.URL] = []
    with _client(asked, max_requests=0, per_host=5) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Role 0", "Role 1"], client, 5)
    assert asked == [] and rows == []
    assert status == {"status": "failed", "error": "RequestBudgetExceeded"}


def test_a_429_from_himalayas_ends_its_terms():
    asked: list[httpx.URL] = []
    with _client(asked, status=429, max_requests=50, per_host=50) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, [f"Role {i}" for i in range(6)], client, 5)
    assert {url.params["q"] for url in asked} == {"Role 0"}  # retries of the first term only
    assert rows == [] and status["status"] == "failed"


def test_a_429_stops_requests_but_later_terms_are_still_served_from_the_cache():
    asked: list[httpx.URL] = []
    with _client(asked) as client:
        role_feeds.role_source_rows(HIMALAYAS, ["Role 2"], client, 5)
    asked.clear()
    with _client(asked, status=429, max_requests=50, per_host=50) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Role 0", "Role 1", "Role 2"], client, 5)
    assert {url.params["q"] for url in asked} == {"Role 0"}  # "Role 1" is never sent
    assert [row["title"] for row in rows] == ["Role 2 0", "Role 2 1", "Role 2 2"]
    assert status == {"status": "partial", "error": "HttpError"}


def test_a_spent_client_budget_stops_requests_but_serves_later_cached_terms():
    asked: list[httpx.URL] = []
    with _client(asked) as client:
        role_feeds.role_source_rows(HIMALAYAS, ["Role 3"], client, 5)
    asked.clear()
    with _client(asked, per_host=1) as client:
        status, rows = role_feeds.role_source_rows(HIMALAYAS, ["Role 0", "Role 1", "Role 2", "Role 3"], client, 5)
    assert [url.params["q"] for url in asked] == ["Role 0"]
    assert len(rows) == 6 and status == {"status": "ok"}
    assert all("page=" not in str(url) for url in asked)
