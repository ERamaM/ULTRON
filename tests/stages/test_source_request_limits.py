"""Per-source request limits from the job APIs' terms: Remotive 2 a minute, Jobicy one pass an hour, Himalayas."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from ultron.core.feeds.role_search import SOURCES
from ultron.infra import home
from ultron.infra.net import HttpClient
from ultron.stages import feeds, role_feeds

REMOTIVE = next(source for source in SOURCES if source.name == "remotive")
BUNDLED = dict(role_feeds.REQUEST_LIMITS)  # read at import, before the autouse fixtures lift the limits
ROW = {"title": "ML Engineer", "company_name": "Acme", "url": "https://remotive.com/remote-jobs/1"}


@pytest.fixture(autouse=True)
def _limits(monkeypatch):
    monkeypatch.setattr(role_feeds, "REQUEST_LIMITS", BUNDLED)


def _log_path():
    return home.ultron_home().joinpath(*role_feeds.CACHE_DIR, role_feeds.REQUEST_LOG)


def _client(asked: list[str]) -> HttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json={"jobs": [ROW]})
    return HttpClient(max_requests=50, max_requests_per_host=50, transport=httpx.MockTransport(handler),
                      resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0)


def test_the_bundled_limits_follow_the_sources_terms():
    assert BUNDLED["remotive.com"][:2] == (2, 60.0)
    assert BUNDLED["jobicy.com"][1] == 3600.0 and BUNDLED["jobicy.com"][2] < 3600.0
    assert BUNDLED["himalayas.app"][0] < 60


def test_remotive_gets_at_most_two_requests_a_minute():
    assert role_feeds.claim_request("remotive.com") and role_feeds.claim_request("www.remotive.com")
    assert not role_feeds.claim_request("remotive.com")
    assert len(json.loads(_log_path().read_text(encoding="utf-8"))["remotive.com"]) == 2


def test_requests_older_than_the_window_no_longer_count():
    _log_path().parent.mkdir(parents=True, exist_ok=True)
    _log_path().write_text(json.dumps({"remotive.com": [time.time() - 61, time.time() - 70]}), encoding="utf-8")
    assert role_feeds.claim_request("remotive.com") and role_feeds.claim_request("remotive.com")
    assert not role_feeds.claim_request("remotive.com")


def test_jobicy_allows_one_pass_an_hour():
    assert role_feeds.claim_request("jobicy.com", 5)
    assert not role_feeds.claim_request("jobicy.com")
    _log_path().write_text(json.dumps({"jobicy.com": [time.time() - 3601] * 5}), encoding="utf-8")
    assert role_feeds.claim_request("jobicy.com", 3)


def test_a_second_jobicy_pass_within_the_hour_is_refused():
    _log_path().parent.mkdir(parents=True, exist_ok=True)
    _log_path().write_text(json.dumps({"jobicy.com": [time.time() - 1200]}), encoding="utf-8")  # 20 minutes ago
    assert not role_feeds.claim_request("jobicy.com")  # one request then, another now: two passes
    _log_path().write_text(json.dumps({"jobicy.com": [time.time() - 120]}), encoding="utf-8")
    assert role_feeds.claim_request("jobicy.com")  # the same pass, still open


def test_hosts_without_a_limit_are_never_counted():
    assert all(role_feeds.claim_request("www.arbeitnow.com") for _ in range(50))
    assert not _log_path().exists()


def test_a_corrupt_log_starts_over():
    _log_path().parent.mkdir(parents=True, exist_ok=True)
    _log_path().write_text("not json", encoding="utf-8")
    assert role_feeds.claim_request("remotive.com")
    _log_path().write_text("[1, 2]", encoding="utf-8")
    assert role_feeds.claim_request("remotive.com")


def test_a_role_search_past_the_limit_sends_nothing_and_serves_the_cache():
    asked: list[str] = []
    terms = ["ML Engineer", "Data Engineer", "Platform Engineer"]
    with _client(asked) as client:
        status, rows = role_feeds.role_source_rows(REMOTIVE, terms, client, 5)
        assert len(asked) == 2 and len(rows) == 2
        assert status == {"status": "partial", "error": role_feeds.RATE_LIMITED}
        # Another command within the minute: the two answers come from the cache, the third term still waits.
        status, rows = role_feeds.role_source_rows(REMOTIVE, terms, client, 5)
        assert len(asked) == 2 and len(rows) == 2 and status["status"] == "partial"
        status, rows = role_feeds.role_source_rows(REMOTIVE, ["Site Reliability"], client, 5)
    assert len(asked) == 2 and rows == []
    assert status == {"status": role_feeds.RATE_LIMITED, "error": role_feeds.RATE_LIMITED}


def test_a_feed_past_its_limit_is_skipped_before_any_request():
    asked: list[str] = []
    errors: list[dict] = []
    source = {"id": "himalayas", "url": "https://himalayas.app/jobs/api", "parser": "himalayas", "max_pages": 3}
    _log_path().parent.mkdir(parents=True, exist_ok=True)
    _log_path().write_text(json.dumps({"himalayas.app": [time.time()] * 18}), encoding="utf-8")
    with _client(asked) as client:
        assert feeds._collect(client, source, 5, errors) == ([], "skipped")  # its 3 pages do not fit in 2
    assert asked == [] and errors == [{"source": "himalayas", "error": role_feeds.RATE_LIMITED, "skipped": True}]


def test_a_rate_limited_role_source_counts_as_skipped(monkeypatch):
    limited = {"status": role_feeds.RATE_LIMITED, "error": role_feeds.RATE_LIMITED}
    monkeypatch.setattr(role_feeds, "role_source_rows", lambda *args, **kwargs: (limited, []))
    errors: list[dict] = []
    profile = {"criteria": {"target_titles": ["ML Engineer"]}}
    batches = list(feeds._role_search_batches(None, profile, 5, errors))
    assert batches and {status for _source, _rows, status in batches} == {"skipped"}
    assert {error["error"] for error in errors} == {role_feeds.RATE_LIMITED}
