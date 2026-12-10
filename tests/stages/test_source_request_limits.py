"""Per-source request limits from the job APIs' terms: Remotive 2 a minute, Jobicy one pass an hour, Himalayas."""

from __future__ import annotations

import json
import sqlite3
import threading
import time

import httpx
import pytest

from ultron.core.feeds.role_search import SOURCES
from ultron.infra import home
from ultron.infra.http_errors import RequestBudgetExceeded
from ultron.infra.net import HttpClient
from ultron.stages import feeds, http_factory, request_limits, role_feeds

REMOTIVE = next(source for source in SOURCES if source.name == "remotive")
BUNDLED = dict(request_limits.REQUEST_LIMITS)  # read at import, before the autouse fixtures lift the limits
ROW = {"title": "ML Engineer", "company_name": "Acme", "url": "https://remotive.com/remote-jobs/1"}
HIMALAYAS_FEED = {"id": "himalayas", "url": "https://himalayas.app/jobs/api", "parser": "himalayas", "max_pages": 3}


@pytest.fixture(autouse=True)
def _limits(monkeypatch):
    monkeypatch.setattr(request_limits, "REQUEST_LIMITS", BUNDLED)


def _log_path():
    return home.ultron_home().joinpath(*request_limits.CACHE_DIR, request_limits.REQUEST_LOG)


def _write_log(data) -> None:
    _log_path().parent.mkdir(parents=True, exist_ok=True)
    _log_path().write_bytes((data if isinstance(data, str) else json.dumps(data)).encode("utf-8"))


def _client(asked: list[str], answers: list[int] | None = None) -> HttpClient:
    statuses = iter(answers or [])

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        status = next(statuses, 200)
        return httpx.Response(status, json={"jobs": [ROW]} if status == 200 else {})
    return HttpClient(max_requests=50, max_requests_per_host=50, transport=httpx.MockTransport(handler),
                      resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
                      request_gate=request_limits.charge_api_request)


def test_the_bundled_limits_follow_the_sources_terms():
    assert BUNDLED["remotive.com"][:2] == (2, 60.0)
    assert BUNDLED["jobicy.com"][1] == 3600.0 and BUNDLED["jobicy.com"][2] < 3600.0
    assert BUNDLED["himalayas.app"][0] < 60


def test_the_run_client_charges_every_request_through_the_limits():
    client = http_factory.client_for_run({"settings": {"max_pages": 1, "max_seeds_per_run": 1,
                                                       "max_requests_per_host": 1, "ats_api_timeout": 5}})
    with client:
        assert client._request_gate is request_limits.charge_api_request


def test_remotive_gets_at_most_two_requests_a_minute():
    assert request_limits.claim_request("remotive.com") and request_limits.claim_request("www.remotive.com")
    assert not request_limits.claim_request("remotive.com")
    assert len(json.loads(_log_path().read_text(encoding="utf-8"))["remotive.com"]["sent"]) == 2


@pytest.mark.parametrize("dot", ["。", "．", "｡"])
def test_a_unicode_dot_alias_of_a_limited_host_is_charged_and_refused(dot):
    asked: list[str] = []
    assert request_limits.claim_request("remotive.com", 2)
    with _client(asked) as client, pytest.raises(request_limits.RateLimited):
        client.request_json(f"https://remotive{dot}com/api/remote-jobs?search=ml")
    assert asked == []


def test_a_redirect_to_a_unicode_dot_alias_of_a_limited_host_is_refused():
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://remotive。com/api/remote-jobs".encode()})

    assert request_limits.claim_request("remotive.com", 2)
    client = HttpClient(max_requests=10, max_requests_per_host=10, transport=httpx.MockTransport(handler),
                        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
                        request_gate=request_limits.charge_api_request)
    with client, pytest.raises(request_limits.RateLimited):
        client.request_json("https://jobs.example.com/feed")
    assert hosts == ["jobs.example.com"]


@pytest.mark.parametrize(("total", "per_host"), [(1, 50), (50, 1)])
def test_an_exhausted_client_claims_no_source_quota(total, per_host):
    asked: list[str] = []
    client = HttpClient(max_requests=total, max_requests_per_host=per_host,
                        transport=httpx.MockTransport(lambda request: asked.append(str(request.url))
                                                      or httpx.Response(200, json={"jobs": []})),
                        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
                        request_gate=request_limits.charge_api_request)
    with client:
        client.request_json("https://remotive.com/api/remote-jobs?search=ml")
        for _ in range(2):  # Codex review: refused before sending, so neither attempt takes a Remotive slot
            with pytest.raises(RequestBudgetExceeded):
                client.request_json("https://remotive.com/api/remote-jobs?search=ml")
    assert len(asked) == 1
    assert len(json.loads(_log_path().read_text(encoding="utf-8"))["remotive.com"]["sent"]) == 1
    assert request_limits.claim_request("remotive.com")  # the second slot of the minute is still free


def test_requests_older_than_the_window_no_longer_count():
    _write_log({"remotive.com": [time.time() - 61, time.time() - 70]})
    assert request_limits.claim_request("remotive.com") and request_limits.claim_request("remotive.com")
    assert not request_limits.claim_request("remotive.com")


def test_jobicy_allows_one_pass_an_hour():
    assert request_limits.claim_request("jobicy.com", 5)
    assert not request_limits.claim_request("jobicy.com")
    _write_log({"jobicy.com": [time.time() - 3601] * 5})
    assert request_limits.claim_request("jobicy.com", 3)


def test_a_second_jobicy_pass_within_the_hour_is_refused():
    _write_log({"jobicy.com": [time.time() - 1200]})  # 20 minutes ago
    assert not request_limits.claim_request("jobicy.com")  # one request then, another now: two passes
    _write_log({"jobicy.com": [time.time() - 120]})
    assert request_limits.claim_request("jobicy.com")  # the same pass, still open


def test_the_next_jobicy_pass_opens_an_hour_after_the_first_request_of_the_last():
    now = time.time()
    _write_log({"jobicy.com": {"pass": now - 61 * 60, "sent": [now - 61 * 60, now - 51 * 60]}})
    assert request_limits.claim_request("jobicy.com")  # minute 61 of a pass opened at 0, with a request at 10
    state = json.loads(_log_path().read_text(encoding="utf-8"))["jobicy.com"]
    assert state["pass"] >= now and len(state["sent"]) == 2  # the request at minute 10 still counts in the hour
    _write_log({"jobicy.com": {"pass": now - 59 * 60, "sent": [now - 59 * 60]}})
    assert not request_limits.claim_request("jobicy.com")


def test_claims_dated_in_the_future_still_count():
    _write_log({"remotive.com": {"pass": time.time() + 3600, "sent": [time.time() + 3600] * 2}})  # clock set back
    assert not request_limits.claim_request("remotive.com")
    state = json.loads(_log_path().read_text(encoding="utf-8"))["remotive.com"]
    assert all(stamp <= time.time() for stamp in state["sent"])  # they expire one window from now, not later


def test_a_room_check_also_repairs_claims_dated_in_the_future():
    _write_log({"himalayas.app": [time.time() + 3600] * 20})
    assert not request_limits.has_room("himalayas.app")
    state = json.loads(_log_path().read_text(encoding="utf-8"))["himalayas.app"]
    assert len(state["sent"]) == 20 and all(stamp <= time.time() for stamp in state["sent"])
    _write_log({"himalayas.app": [time.time() - 5]})
    assert request_limits.has_room("himalayas.app")
    assert json.loads(_log_path().read_text(encoding="utf-8")) == {"himalayas.app": [pytest.approx(time.time() - 5, abs=2)]}


def test_hosts_without_a_limit_are_never_counted():
    assert all(request_limits.claim_request("www.arbeitnow.com") for _ in range(50))
    assert not _log_path().exists()


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_a_corrupt_log_fails_closed_for_one_window(text):
    _write_log(text)
    assert not request_limits.claim_request("remotive.com")
    assert not request_limits.claim_request("himalayas.app")  # every limited source waits
    state = json.loads(_log_path().read_text(encoding="utf-8"))
    state["remotive.com"] = {"pass": time.time() - 61, "sent": [time.time() - 61] * 2}
    _write_log(state)
    assert request_limits.claim_request("remotive.com")


def test_a_corrupt_host_entry_fails_closed_for_that_source_only():
    _write_log({"remotive.com": {"sent": "x"}, "himalayas.app": []})
    assert not request_limits.claim_request("remotive.com")
    assert request_limits.claim_request("himalayas.app")
    assert not request_limits.claim_request("remotive.com")  # reset to a full window, not left corrupt


def test_concurrent_claims_never_exceed_the_limit():
    results: list[bool] = []
    threads = [threading.Thread(target=lambda: results.append(request_limits.claim_request("remotive.com")))
               for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False] * 6 + [True] * 2


def test_an_unwritable_log_raises_a_quota_state_error(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only")
    monkeypatch.setattr(request_limits, "atomic_write_text", refuse)
    with pytest.raises(request_limits.QuotaStateError):
        request_limits.claim_request("remotive.com")
    assert request_limits.claim_request("arbeitnow.com")  # unlimited hosts never touch the log


def test_an_unavailable_lock_raises_a_quota_state_error(monkeypatch):
    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(request_limits, "open_file_lock", locked)
    with pytest.raises(request_limits.QuotaStateError):
        request_limits.has_room("himalayas.app")


def test_only_api_and_feed_requests_count():
    assert request_limits.is_api_request("https://remotive.com/api/remote-jobs?search=x")
    assert request_limits.is_api_request("https://jobicy.com/?feed=job_feed")
    assert request_limits.is_api_request("https://himalayas.app/jobs/api/search?q=x")
    assert not request_limits.is_api_request("https://remotive.com/remote-jobs/software-dev/acme-1")
    assert not request_limits.is_api_request("https://www.arbeitnow.com/api/job-board-api")
    assert not request_limits.is_api_request("http://[::1")
    request_limits.charge_api_request("https://remotive.com/remote-jobs/1")
    assert not _log_path().exists()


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


def test_every_retry_is_charged():
    asked: list[str] = []
    with _client(asked, answers=[503, 200]) as client:
        status, rows = role_feeds.role_source_rows(REMOTIVE, ["ML Engineer", "Data Engineer"], client, 5)
    assert len(asked) == 2 and len(rows) == 1  # the retry used the second slot: the second term waits
    assert status == {"status": "partial", "error": role_feeds.RATE_LIMITED}


def test_a_role_source_with_an_unusable_log_reports_it(monkeypatch):
    monkeypatch.setattr(request_limits, "atomic_write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("ro")))
    asked: list[str] = []
    with _client(asked) as client:
        status, rows = role_feeds.role_source_rows(REMOTIVE, ["ML Engineer"], client, 5)
    assert asked == [] and rows == []
    assert status == {"status": "failed", "error": request_limits.QUOTA_STATE_ERROR}


def test_a_limited_local_feed_is_charged_too():
    asked: list[str] = []
    feed = {"id": "remotive", "url": "https://remotive.com/api/remote-jobs", "parser": "remotive"}
    _write_log({"remotive.com": [time.time()] * 2})
    with _client(asked) as client:
        status, rows = role_feeds.local_feed_rows(feed, client, 5)
    assert asked == [] and rows == []
    assert status == {"status": role_feeds.RATE_LIMITED, "error": role_feeds.RATE_LIMITED}


def test_a_feed_past_its_limit_is_skipped_before_any_request():
    asked: list[str] = []
    errors: list[dict] = []
    _write_log({"himalayas.app": [time.time()] * 18})
    with _client(asked) as client:
        assert feeds._collect(client, HIMALAYAS_FEED, 5, errors) == ([], "skipped")  # its 3 pages do not fit in 2
    assert asked == [] and errors == [{"source": "himalayas", "error": role_feeds.RATE_LIMITED, "skipped": True}]


def test_a_feed_with_an_unusable_log_fails_alone(monkeypatch):
    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("readonly")
    monkeypatch.setattr(request_limits, "open_file_lock", locked)
    asked: list[str] = []
    errors: list[dict] = []
    other = {"id": "arbeitnow", "url": "https://www.arbeitnow.com/api/job-board-api", "parser": "arbeitnow",
             "max_pages": 1}
    with _client(asked) as client:
        assert feeds._collect(client, HIMALAYAS_FEED, 5, errors) == ([], "failed")
        assert feeds._collect(client, other, 5, errors)[1] == "ok"  # the sweep goes on with the other sources
    assert errors == [{"source": "himalayas", "error": request_limits.QUOTA_STATE_ERROR}]
    assert all("himalayas" not in url for url in asked)


def test_a_rate_limited_role_source_counts_as_skipped(monkeypatch):
    limited = {"status": role_feeds.RATE_LIMITED, "error": role_feeds.RATE_LIMITED}
    monkeypatch.setattr(role_feeds, "role_source_rows", lambda *args, **kwargs: (limited, []))
    errors: list[dict] = []
    profile = {"criteria": {"target_titles": ["ML Engineer"]}}
    batches = list(feeds._role_search_batches(None, profile, 5, errors))
    assert batches and {status for _source, _rows, status in batches} == {"skipped"}
    assert {error["error"] for error in errors} == {role_feeds.RATE_LIMITED}
