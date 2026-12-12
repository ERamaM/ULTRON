"""Durable exact-host quarantines for strict sweeps with independent HTTP clients."""

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import httpx
import pytest

from ultron.core.extractors.text import strict_challenge_html
from ultron.infra.host_quarantine import HostQuarantine
from ultron.infra.http_errors import HostBlocked, RequestBudgetExceeded, SourceChallenge
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.storage import runs


@pytest.fixture
def strict_run(monkeypatch):
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    profiles.install_example()
    return runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))


def _client(run, handle, **overrides):
    return http_factory.client_for_run(
        run, transport=httpx.MockTransport(handle), resolver=lambda *_: ["93.184.216.34"],
        sleep=lambda _: None, min_interval_per_host=0, **overrides,
    )


@pytest.mark.parametrize("status", [403, 429])
def test_stale_client_never_revisits_denied_host(strict_run, status):
    hits = []
    blocked = "https://example.com/vacancies/123"
    sibling = "https://jobs.example.com/vacancies/42"

    def handle(request):
        hits.append(str(request.url))
        return httpx.Response(status if str(request.url) == blocked else 200, json={"ok": True})

    with _client(strict_run, handle) as first, _client(strict_run, handle) as stale:
        assert first.get_text(blocked)[0] == status
        assert stale.request_json(sibling) == {"ok": True}
        with pytest.raises(HostBlocked):
            stale.request_json(blocked)
        assert stale.requests_made == 1
    with _client(strict_run, handle) as fresh:
        with pytest.raises(HostBlocked):
            fresh.request_json(blocked)
        assert fresh.requests_made == 0
    assert hits == [blocked, sibling]


@pytest.mark.parametrize("challenge", [False, True])
def test_host_with_pending_attempt_is_refused_by_another_client(strict_run, challenge, monkeypatch):
    started, finish = Event(), Event()
    hits = []
    url = "https://example.com/vacancies/123"

    def handle(request):
        hits.append(str(request.url))
        if len(hits) == 1:
            started.set()
            assert finish.wait(5)
            if challenge:
                return httpx.Response(200, text="<html><head><title>Attention required</title></head><body>Please verify you are human.</body></html>")
        return httpx.Response(200, json={"ok": True})

    with (_client(strict_run, handle, challenge_detector=strict_challenge_html) as first,
          _client(strict_run, handle) as second,
          ThreadPoolExecutor(max_workers=1) as executor):
        if challenge:
            monkeypatch.setattr(http_factory, "_save_state", lambda *_: None)
        pending = executor.submit(first.get_text, url)
        try:
            assert started.wait(5)
            with pytest.raises(HostBlocked):
                second.request_json(url)
            assert second.requests_made == 0
        finally:
            finish.set()
        if challenge:
            with pytest.raises(SourceChallenge):
                pending.result(5)
            with pytest.raises(HostBlocked):
                second.request_json(url)
            assert second.requests_made == 0
        else:
            assert pending.result(5)[0] == 200
            assert second.request_json(url) == {"ok": True}
    assert hits == ([url] if challenge else [url, url])


def test_strict_quarantine_survives_failed_telemetry_save(strict_run, monkeypatch):
    hits = []
    url = "https://example.com/vacancies/123"

    def handle(request):
        hits.append(str(request.url))
        return httpx.Response(429)

    with _client(strict_run, handle) as first:
        monkeypatch.setattr(http_factory, "_save_state", lambda *_: None)
        assert first.get_text(url)[0] == 429
    # Simulate an older process replacing the best-effort counters and mode flag.
    telemetry = runs.run_dir(strict_run["run_id"]) / http_factory.VENDOR_STATE_FILE
    telemetry.write_text("{}", encoding="utf-8")
    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE")
    with _client(strict_run, handle) as fresh:
        assert fresh.strict_source_quarantine
        with pytest.raises(HostBlocked):
            fresh.request_json(url)
    assert hits == [url]


def test_existing_strict_blocks_are_imported_before_any_request(strict_run, monkeypatch):
    telemetry = runs.run_dir(strict_run["run_id"]) / http_factory.VENDOR_STATE_FILE
    telemetry.write_text(json.dumps({
        "strict_source_quarantine": True, "host_blocks": {"example.com": {"status": 403}},
    }), encoding="utf-8")
    with _client(strict_run, lambda _: pytest.fail("must not send a request")):
        pass
    telemetry.write_text("{}", encoding="utf-8")
    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE")
    with (_client(strict_run, lambda _: pytest.fail("must not send a request")) as client,
          pytest.raises(HostBlocked)):
        client.request_json("https://example.com/vacancies/123")


def test_pending_and_abandoned_attempts_are_visible_to_another_process(tmp_path):
    path = tmp_path / "strict_hosts.sqlite"
    host = "example.com"
    check = """
import sys
from pathlib import Path

from ultron.infra.host_quarantine import HostQuarantine
from ultron.infra.http_errors import HostBlocked

try:
    with HostQuarantine(Path(sys.argv[1])).reserve(sys.argv[2]):
        raise AssertionError("a second process reserved the same host")
except HostBlocked:
    pass
"""
    quarantine = HostQuarantine(path)
    with quarantine.reserve(host) as attempt:
        attempt.dispatched = True
        subprocess.run([sys.executable, "-c", check, str(path), host], check=True, timeout=15)

    subprocess.run([sys.executable, "-c", check, str(path), host], check=True, timeout=15)


def test_failed_postresponse_release_leaves_host_reserved(strict_run):
    hits = []
    url = "https://example.com/vacancies/123"

    def handle(request):
        hits.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    path = runs.run_dir(strict_run["run_id"]) / http_factory.HOST_QUARANTINE_FILE
    with _client(strict_run, handle) as first:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""
                CREATE TRIGGER reject_release BEFORE DELETE ON hosts
                BEGIN SELECT RAISE(FAIL, 'could not release'); END
            """)
        with pytest.raises(RequestBudgetExceeded, match="strict host quarantine unavailable"):
            first.request_json(url)
    with _client(strict_run, handle) as fresh, pytest.raises(HostBlocked):
        fresh.request_json(url)
    assert hits == [url]


def test_unusable_sidecar_refuses_before_charging(strict_run, monkeypatch):
    folder = runs.run_dir(strict_run["run_id"])
    path = folder / http_factory.HOST_QUARANTINE_FILE
    path.write_text("invalid sqlite data", encoding="utf-8")
    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE")
    with _client(strict_run, lambda _: pytest.fail("must not send a request")) as client:
        with pytest.raises(RequestBudgetExceeded, match="strict host quarantine unavailable") as refused:
            client.request_json("https://example.com/vacancies/123")
        assert refused.value.scope == "host"
        assert refused.value.host == "example.com"
        assert client.requests_made == 0


def test_missing_run_store_refuses_before_charging(strict_run, tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "run_dir", lambda _: tmp_path / "missing-run")
    with _client(strict_run, lambda _: pytest.fail("must not send a request")) as client:
        with pytest.raises(RequestBudgetExceeded, match="strict host quarantine unavailable"):
            client.request_json("https://example.com/vacancies/123")
        assert client.requests_made == 0


def test_known_unsent_failure_releases_host(strict_run):
    url = "https://example.com/vacancies/123"
    with _client(strict_run, lambda _: pytest.fail("must not send a request")) as limited:
        limited.max_requests = 0
        with pytest.raises(RequestBudgetExceeded, match="global request budget of 0 exhausted"):
            limited.request_json(url)
        assert limited.requests_made == 0
    with _client(strict_run, lambda _: httpx.Response(200, json={"ok": True})) as next_client:
        assert next_client.request_json(url) == {"ok": True}



@pytest.mark.parametrize(("error", "retry"), [(httpx.ConnectError, True), (httpx.ReadTimeout, False)])
def test_retry_depends_on_whether_transport_reached_dispatch(strict_run, error, retry):
    hits = []
    url = "https://example.com/vacancies/123"

    def handle(request):
        hits.append(str(request.url))
        if len(hits) == 1:
            raise error("simulated transport failure")
        return httpx.Response(200, json={"ok": True})

    with _client(strict_run, handle) as first:
        if retry:
            assert first.request_json(url) == {"ok": True}
        else:
            with pytest.raises(HostBlocked):
                first.request_json(url)
    assert hits == [url] * (2 if retry else 1)
