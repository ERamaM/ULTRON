"""One additional batch of individual openings within a Full search."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.stages import http_factory, sweep
from ultron.stages.candidates import add_candidates
from ultron.stages.evaluate import pending_batch, record_evaluations
from ultron.stages.finalize import finalize
from ultron.storage import runs

PAGE = (Path(__file__).resolve().parents[1] / "fixtures/pages/greenhouse_job.html").read_text(encoding="utf-8")
BASE = "https://careers.example.org/jobs/"
NEW = "https://open.example.com/positions/"


@pytest.fixture
def traffic(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    log = []

    def handler(request):
        log.append(str(request.url))
        route = request.url.path
        if route == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /positions/private\n")
        if route.endswith("/moved"):
            return httpx.Response(302, headers={"location": NEW + "elsewhere"})
        if route.endswith("/challenge"):
            return httpx.Response(403)
        if not str(request.url).startswith((BASE, NEW)) or route.endswith("/gone"):
            return httpx.Response(410)
        name = "Company " + route.split("/")[-1]
        html = PAGE.replace("Acme", name).replace("LLM systems", f"LLM systems for {name} with NLP and Python")
        return httpx.Response(200, text=html)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return log


def _file(run_id, *rows):
    path = runs.run_dir(run_id) / "agent_extra.jsonl"
    runs.write_jsonl(path, [{"url": r} if isinstance(r, str) else r for r in rows])
    return path


def _swept(log, max_pages=1000):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_pages": max_pages})
    runs.mark_stage(run_id, "new")
    add_candidates(run_id, _file(run_id, BASE + "one"))
    sweep.sweep_run(run_id)
    assert log.count(BASE + "one") == 1
    log.clear()
    return run_id


def _judge(run_id):
    [item] = pending_batch(run_id)["items"]
    decision = {"keep": True, "verdict": "keep", "is_senior": True, "is_allowed_family": True, "is_full_remote": True}
    record_evaluations(run_id, _file(run_id, {"identity_key": item["identity_key"], "evaluation": decision}))
    return item["identity_key"]


def test_extend_preserves_judgments_and_does_not_repeat_the_sweep(traffic, capsys):
    run_id = _swept(traffic)
    key = _judge(run_id)
    directory = runs.run_dir(run_id)
    before = (directory / "evaluations.jsonl").read_bytes()
    batch = _file(run_id, BASE + "one?utm_source=abc", {"url": NEW + "two", "query": "second search"}, NEW + "two")
    assert main(["run", "extend", "--run", run_id, "--from", str(batch)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["added"] == out["fetched"] == out["evaluations_retained"] == 1
    assert out["duplicates"] == 2 and out["evaluation_queue"]["pending"] == 1
    assert out["unrechecked_keeps"] == 1
    assert traffic == ["https://open.example.com/robots.txt", NEW + "two"]
    [added] = pending_batch(run_id)["items"]
    assert added["identity_key"] != key
    assert runs.read_jsonl(directory / "candidates.jsonl")[-1]["query"] == "second search"
    assert (directory / "evaluations.jsonl").read_bytes() == before
    traffic.clear()
    assert sweep.sweep_run(run_id)["ran"] == []
    assert not traffic and pending_batch(run_id)["pending"] == 1
    _judge(run_id)
    assert finalize(run_id)["roles"] == 2


def test_room_is_shared_and_an_extension_cannot_repeat(traffic):
    run_id = _swept(traffic, 2)
    assert sweep.sweep_run(run_id)["extension_capacity"] == 1
    out = sweep.extend_run(run_id, _file(run_id, NEW + "two", NEW + "three"))
    assert out["added"] == out["fetched"] == 1 and out["capped"] == 1
    assert NEW + "three" not in traffic
    assert sweep.sweep_run(run_id)["extension_capacity"] == 0
    with pytest.raises(ValueError):
        sweep.extend_run(run_id, _file(run_id, NEW + "four"))
    assert NEW + "four" not in traffic


def test_robots_redirects_and_expired_openings(traffic):
    run_id = _swept(traffic)
    result = sweep.extend_run(run_id, _file(run_id, NEW + "private", NEW + "moved", NEW + "gone"))
    assert result["added"] == result["failed"] == 3
    assert traffic == ["https://open.example.com/robots.txt", NEW + "moved", NEW + "gone"]
    reasons = {e["error"] for e in runs.read_jsonl(runs.run_dir(run_id) / "fetch_errors.jsonl")}
    assert reasons == {"robots_restricted", "inaccessible", "expired_or_closed"}


def test_invalid_and_duplicate_hits_do_not_use_the_batch_or_create_boards(traffic):
    run_id = _swept(traffic)
    directory = runs.run_dir(run_id)
    path = _file(
        run_id, BASE + "one", NEW.replace("https", "http") + "abc", "https://127.0.0.1/x",
        "https://example.com/careers", {"url": NEW, "employer_index": True},
        "https://jobs.lever.co/other", "https://www.linkedin.com/jobs/123",
        "https://open.example.com:8443/jobs/two", "https://jobgether.com/job/123",
    )
    out = sweep.extend_run(run_id, path)
    assert out["added"] == out["requests"] == 0
    assert out["extension_capacity"] == 40
    assert out["blocked"] == out["duplicates"] == out["aggregator"] == 1
    assert out["listings"] == 2 and out["rejected"] == 4
    assert not traffic and not runs.read_jsonl(directory / runs.SEARCH_PROPOSALS_FILE)
    assert sweep.extend_run(run_id, _file(run_id, NEW + "next"))["added"] == 1


@pytest.mark.parametrize("size", [0, 41])
def test_one_small_jsonl_batch(traffic, size):
    run_id = _swept(traffic)
    with pytest.raises(ValueError, match="1 to 40"):
        sweep.extend_run(run_id, _file(run_id, *([BASE + "two"] * size)))
    assert not traffic


def test_source_file_checks_are_local(traffic, tmp_path):
    run_id = _swept(traffic)
    path = tmp_path / "agent_missing.jsonl"
    with pytest.raises(ValueError, match="JSONL"):
        sweep.extend_run(run_id, path)
    path.write_text("x" * 512_001, encoding="utf-8")
    with pytest.raises(ValueError, match="JSONL"):
        sweep.extend_run(run_id, path)
    assert not traffic


def test_extension_stops_on_a_host_denial(traffic):
    run_id = _swept(traffic)
    out = sweep.extend_run(run_id, _file(run_id, NEW + "challenge", NEW + "two", BASE + "three"))
    assert out["failed"] == 2 and out["fetched"] == 1
    assert NEW + "challenge" in traffic
    assert NEW + "two" not in traffic
    assert BASE + "three" in traffic


def test_prior_denial_also_prevents_a_robots_request(traffic):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    add_candidates(run_id, _file(run_id, NEW + "challenge"))
    sweep.sweep_run(run_id)
    traffic.clear()
    out = sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert out["failed"] == 1
    assert not traffic


def test_no_extension_for_finalized_run(traffic):
    run_id = _swept(traffic)
    finalize(run_id)
    with pytest.raises(ValueError):
        sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert not traffic


def test_no_extension_after_changing_the_evidence(traffic):
    run_id = _swept(traffic)
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", [])
    with pytest.raises(ValueError, match="capacity"):
        sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert not traffic


def test_stale_evidence_cannot_be_extended(traffic, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from ultron.stages import extension

    class Late(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return datetime.now(tz) + timedelta(hours=1)

    run_id = _swept(traffic)
    monkeypatch.setattr(extension, "datetime", Late)
    with pytest.raises(ValueError, match="capacity"):
        sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert not traffic


def test_new_discovery_inputs_must_be_swept(traffic):
    run_id = _swept(traffic)
    add_candidates(run_id, _file(run_id, NEW + "two"))
    with pytest.raises(ValueError, match="inputs changed"):
        sweep.extend_run(run_id, _file(run_id, NEW + "three"))
    assert not traffic
    assert sweep.sweep_run(run_id)["extension_capacity"] == 0


def test_interrupted_publication_restores_the_original_queue_and_keeps_the_claim(traffic, monkeypatch):
    run_id = _swept(traffic)
    _judge(run_id)
    directory = runs.run_dir(run_id)
    files = ("postings.jsonl", "candidates.jsonl", "ambiguous.jsonl", "evaluations.jsonl", "run.json")
    before = {name: (directory / name).read_bytes() for name in files}

    def stop(_):
        assert "filter" not in runs.load_run(run_id)["stages_done"]
        raise OSError("disk full")

    with monkeypatch.context() as local:
        local.setattr(sweep._Sweep, "_record_extension", stop)
        with pytest.raises(OSError, match="disk full"):
            sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert all((directory / name).read_bytes() == data for name, data in before.items())
    assert NEW + "two" in traffic
    traffic.clear()
    assert not sweep.sweep_run(run_id)["ran"]
    with pytest.raises(ValueError):
        sweep.extend_run(run_id, _file(run_id, NEW + "three"))
    assert not traffic


def test_cli_excludes_competing_writers_and_requires_filter(traffic, capsys):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    args = ["run", "extend", "--run", run_id, "--from", str(_file(run_id, NEW + "two"))]
    assert main(args) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "stage_order"
    with runs.lock_candidate_inputs(run_id):
        for command in (args, ["finalize", "--run", run_id], ["filter", "--run", run_id]):
            assert main(command) != 0
            assert json.loads(capsys.readouterr().out)["error"] == "sweep_running"
    assert not traffic


def test_listing_with_tracking_params_and_duplicate_slugs_are_not_openings(traffic):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    add_candidates(run_id, _file(run_id, NEW + "123456-engineer"))
    sweep.sweep_run(run_id)
    traffic.clear()
    rows = (NEW + "123456-other-slug", "https://example.com/careers?utm_source=web")
    result = sweep.extend_run(run_id, _file(run_id, *rows))
    assert not traffic
    assert result["duplicates"] == result["listings"] == 1


@pytest.mark.parametrize("interrupt", [False, True])
def test_standalone_read_consumes_the_prior_allowance_even_for_identical_results(traffic, interrupt, monkeypatch):
    from ultron.stages import fetch
    from ultron.stages.filter import filter_run

    run_id = _swept(traffic)
    if interrupt:
        with monkeypatch.context() as local:
            local.setattr(fetch, "fetch_posting", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
            with pytest.raises(KeyboardInterrupt):
                fetch.fetch(run_id)
    else:
        fetch.fetch(run_id)
        filter_run(run_id)
    traffic.clear()
    with pytest.raises(ValueError, match="capacity"):
        sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert not traffic


@pytest.mark.parametrize("port", ["", ":443"])
def test_previously_denied_robot_host_is_not_touched(traffic, monkeypatch, port):
    from ultron.core.discovery.employer_links import EMPLOYER_INDEX

    def missing(request):
        traffic.append(str(request.url))
        return httpx.Response(403)

    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    directory = runs.run_dir(run_id)
    add_candidates(run_id, _file(run_id, NEW + "first"))
    [item] = runs.read_jsonl(directory / "candidates.jsonl")
    item["source_type"] = EMPLOYER_INDEX
    runs.write_jsonl(directory / "candidates.jsonl", [item])
    runs.mark_stage(run_id, "discover_ats")
    http_factory.set_test_overrides(transport=httpx.MockTransport(missing))
    monkeypatch.setattr(sweep, "discover_feeds", lambda *_: {})
    monkeypatch.setattr(sweep, "discover_ats", lambda *_: {})
    # The standalone discovery leaves an explicit derived posting for the sweep to visit first.
    sweep.sweep_run(run_id)
    assert traffic == ["https://open.example.com/robots.txt"]
    traffic.clear()
    url = NEW.replace(".com/", f".com{port}/") + "other"
    out = sweep.extend_run(run_id, _file(run_id, url))
    assert not traffic and out["failed"] == 1


def test_old_board_identity_blocks_the_same_employer_numeric_job_id(traffic):
    from ultron.stages import extension

    run_id = _swept(traffic)
    d = runs.run_dir(run_id)
    [old] = runs.read_jsonl(d / "postings.jsonl")
    old["candidate"].update(source_type="ats_api", source_key="greenhouse:acme")
    old["identity_key"] = "greenhouse:acme:5830044"
    old["job"]["company"] = "Acme"
    runs.write_jsonl(d / "postings.jsonl", [old])
    summary = {"fetched": 1, "failed": 0, "requests": 1, "requests_by_domain": []}
    run = runs.load_run(run_id)
    budget = extension.allowance(run, d, summary)
    urls = ("https://acme.com/careers/5830044/engineer", "https://other.example.org/jobs/5830044/")
    batch = extension.prepare(run, d, _file(run_id, *urls), budget)
    assert batch.counts["duplicates"] == 1
    assert [item.source_url for item in batch.links.values()] == [urls[1]]


def test_extension_will_not_replay_a_verdict_about_superseded_evidence(traffic, monkeypatch):
    from ultron.stages import extension
    from ultron.stages.evaluate import RecordError

    run_id = _swept(traffic)
    key = _judge(run_id)
    [old] = runs.read_jsonl(runs.run_dir(run_id) / "evaluations.jsonl")
    classify = extension.classify_postings

    def change(*a, **kw):
        kept, ambiguous, discarded, reasons = classify(*a, **kw)
        item = next(row for row in kept + ambiguous if row["identity_key"] == key)
        item["location_copies"] = ["Madrid", "Lisbon"]
        return kept, ambiguous, discarded, reasons

    monkeypatch.setattr(extension, "classify_postings", change)
    outcome = sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert outcome["evaluations_cleared"] == 1
    assert "evaluate" not in runs.load_run(run_id)["stages_done"]
    with pytest.raises(RecordError, match="review_token"):
        record_evaluations(run_id, _file(run_id, old))
    item = next(i for i in pending_batch(run_id)["items"] if i["identity_key"] == key)
    assert item["other_listed_locations"] == ["Madrid", "Lisbon"]
    record_evaluations(run_id, _file(run_id, {**old, "review_token": item["review_token"]}))
    assert pending_batch(run_id)["pending"] == 1


@pytest.mark.parametrize("kind", ["global", "vendor"])
def test_error_preserves_prior_evidence(traffic, monkeypatch, kind):
    from ultron.infra.http_errors import RequestBudgetExceeded, VendorBlocked
    from ultron.stages import fetch

    run_id = _swept(traffic)
    _judge(run_id)
    failure = VendorBlocked("workday", "open.example.com") if kind == "vendor" else RequestBudgetExceeded()

    def exhausted(*args, **kwargs):
        raise failure

    monkeypatch.setattr(fetch, "fetch_posting", exhausted)
    out = sweep.extend_run(run_id, _file(run_id, NEW + "two"))
    assert out["failed"] == out["evaluations_retained"] == 1
    [error] = runs.read_jsonl(runs.run_dir(run_id) / "fetch_errors.jsonl")
    assert error["error"] == ("vendor_blocked" if kind == "vendor" else "global_budget_exhausted")


def test_host_limit_still_applies_to_the_original_host(traffic):
    run_id = _swept(traffic, 2)
    result = sweep.extend_run(run_id, _file(run_id, BASE + "new"))
    assert result["failed"] == result["requests"] == 1
    assert traffic == ["https://careers.example.org/robots.txt"]
