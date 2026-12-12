"""A fetch cut short resumes from its checkpoint instead of sending every request again."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ultron import seeds
from ultron.core.models import CandidateUrl
from ultron.profiles import store as profiles
from ultron.stages import fetch as fetch_stage
from ultron.stages import fetch_progress, http_factory
from ultron.stages.fetch import fetch
from ultron.storage import runs

PAGE = (Path(__file__).resolve().parents[1] / "fixtures" / "pages" / "greenhouse_job.html").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _web(n: int) -> list[CandidateUrl]:
    return [
        CandidateUrl(query_id=f"web:q:{i}", query="q", source_url=f"https://jobs.example.org/job/{i}",
                     normalized_url=f"https://jobs.example.org/job/{i}", domain="jobs.example.org",
                     source_type="web_search", source_key="web_search")
        for i in range(1, n + 1)
    ]


def _run(handler, candidates: list[CandidateUrl]) -> tuple[str, Path]:
    profiles.install_example()
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0, max_requests=10_000,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    out = runs.run_dir(run_id)
    runs.write_jsonl(out / "candidates.jsonl", candidates)
    runs.mark_stage(run_id, "discover_ats")
    return run_id, out


def test_a_fetch_cut_short_resumes_without_asking_finished_pages_again(monkeypatch):
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.path.endswith("/3"):
            return httpx.Response(404, text="gone")
        return httpx.Response(200, text=PAGE)

    run_id, out = _run(handler, _web(4))
    real = fetch_stage.fetch_posting
    calls = {"n": 0}

    def stop_on_the_fourth(candidate, client, allowed, **kwargs):
        calls["n"] += 1
        if calls["n"] == 4:
            raise KeyboardInterrupt  # the session ends mid-fetch
        return real(candidate, client, allowed, **kwargs)

    monkeypatch.setattr(fetch_stage, "fetch_posting", stop_on_the_fourth)
    with pytest.raises(KeyboardInterrupt):
        fetch(run_id)
    assert len(fetch_progress.load_progress(out)) == 3  # two postings and the 404 are checkpointed
    first = len(asked)

    monkeypatch.setattr(fetch_stage, "fetch_posting", real)
    summary = fetch(run_id)
    assert summary["resumed"] == 3 and summary["fetched"] == 3 and summary["failed"] == 1
    assert [url for url in asked[first:] if url.startswith("https://jobs.example.org/job/")] == [
        "https://jobs.example.org/job/4"]
    assert not fetch_progress.progress_path(out).exists()  # a finished fetch leaves no checkpoint
    assert "resumed" not in fetch(run_id)  # and a later fetch starts over


def test_budget_errors_are_not_checkpointed_but_page_errors_are(tmp_path):
    fetch_progress.record_error(tmp_path, "a", {"url": "u", "error": "vendor_budget_exhausted: greenhouse"})
    fetch_progress.record_error(tmp_path, "b", {"url": "u", "error": "skipped_vendor_budget_exhausted"})
    fetch_progress.record_error(tmp_path, "c", {"url": "u", "error": "http_error: HTTP 404", "status": 404})
    fetch_progress.record_error(tmp_path, "d", {"url": "u", "error": "http_error: timed out", "status": None})
    fetch_progress.record_error(tmp_path, "e", {"url": "u", "error": "http_error: HTTP 503", "status": 503})
    fetch_progress.record_error(tmp_path, "f", {"url": "u", "error": "host_blocked"})
    fetch_progress.record_error(tmp_path, "g", {"url": "u", "error": "expired_or_closed"})
    fetch_progress.record_error(tmp_path, "h", {"url": "u", "error": "url_rejected: dns_resolution_failed"})
    fetch_progress.record_error(tmp_path, "i", {"url": "u", "error": "inaccessible: rate limited", "status": 429})
    fetch_progress.record_error(tmp_path, "j", {"url": "u", "error": "inaccessible: gone", "status": 410})
    fetch_progress.record_error(tmp_path, "k", {"url": "u", "error": "url_rejected: private_address"})
    fetch_progress.record_error(tmp_path, "l", {"url": "u", "error": "something_new"})
    assert list(fetch_progress.load_progress(tmp_path)) == ["c", "g", "j", "k"]


def test_a_line_cut_off_mid_write_is_ignored(tmp_path):
    fetch_progress.record_posting(tmp_path, "a", {"identity_key": "a"})
    with fetch_progress.progress_path(tmp_path).open("a", encoding="utf-8") as handle:
        handle.write('["not an outcome"]\n{"identity_key": "b", "posting": {"tit')
    assert list(fetch_progress.load_progress(tmp_path)) == ["a"]
    # The cut-off tail is dropped, so the next outcome lands on a line of its own.
    fetch_progress.record_posting(tmp_path, "c", {"identity_key": "c"})
    assert list(fetch_progress.load_progress(tmp_path)) == ["a", "c"]
    fetch_progress.clear_progress(tmp_path)
    assert fetch_progress.load_progress(tmp_path) == {}


def test_a_write_cut_inside_a_multibyte_character_keeps_the_finished_outcomes(tmp_path):
    # Codex review of #195: a write cut after 0xc3 made every later load fail with UnicodeDecodeError.
    fetch_progress.record_posting(tmp_path, "a", {"title": "Ingeniería"})
    with fetch_progress.progress_path(tmp_path).open("ab") as handle:
        handle.write(b'{"identity_key": "b", "posting": {"title": "Ingenier' + b"\xc3")
    assert list(fetch_progress.load_progress(tmp_path)) == ["a"]
    fetch_progress.record_posting(tmp_path, "c", {"title": "Diseño"})
    assert list(fetch_progress.load_progress(tmp_path)) == ["a", "c"]


@pytest.mark.parametrize("old_status", [200, 404])
@pytest.mark.parametrize("old_source", ["feed:alpha", "employer_index"])
def test_resume_after_replacing_a_source_keeps_only_compatible_progress(old_status, old_source, monkeypatch):
    first, unchanged, stop = _web(3)
    old = first.model_copy(update={"source_type": old_source, "source_key": old_source})
    replacement = first.model_copy(update={"source_type": "feed:replacement", "source_key": "feed:replacement"})
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /internal")
        if request.url.path == "/job/1" and asked.count("/job/1") == 1:
            return httpx.Response(old_status, text=PAGE)
        return httpx.Response(200, text=PAGE)

    run_id, out = _run(handler, [old, unchanged, stop])
    record = fetch_progress.record_posting

    def stop_after_two(directory, identity, posting):
        record(directory, identity, posting)
        if len(fetch_progress.load_progress(directory)) == 3:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(fetch_progress, "record_posting", stop_after_two)
        save_error = fetch_progress.record_error

        def stop_after_error(directory, identity, error):
            save_error(directory, identity, error)
            if len(fetch_progress.load_progress(directory)) == 3:
                raise KeyboardInterrupt

        patch.setattr(fetch_progress, "record_error", stop_after_error)
        with pytest.raises(KeyboardInterrupt):
            fetch(run_id)
    runs.write_jsonl(out / "candidates.jsonl", [replacement, unchanged, stop])
    assert fetch(run_id)["resumed"] == 2
    assert (asked.count("/job/1"), asked.count("/job/2"), asked.count("/job/3")) == (2, 1, 1)
    assert [r["candidate"]["source_type"] for r in runs.read_jsonl(out / "postings.jsonl")] == [
        "feed:replacement", "web_search", "web_search",
    ]
