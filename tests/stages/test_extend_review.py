"""Direct employer evidence and selective freshness checks during an optional Full extension."""

from __future__ import annotations

import json

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.stages import http_factory, sweep
from ultron.stages.candidates import add_candidates
from ultron.stages.evaluate import RecordError, pending_batch, record_evaluations
from ultron.stages.filter import filter_run
from ultron.stages.finalize import finalize
from ultron.storage import runs

TITLE = "Senior ML Engineer"
KEEP = {"keep": True, "verdict": "keep", "is_senior": True, "is_allowed_family": True, "is_full_remote": True}


def _row(company, path="opening"):
    return {"url": f"https://careers.{company.lower()}.example/jobs/{path}", "title": TITLE, "company": company}


def _html(company, title=TITLE, *, place="Spain", note="", expired=False, hide=False):
    body = (f"{company} is hiring a {title} to build LLM systems with NLP and Python. "
            f"Work fully remotely from {place}. You will work with a cross-functional team "
            f"building models and testing AI software for {company}. {note} Apply now.")
    schema = {"@type": "JobPosting", "title": title, "description": body,
              "jobLocation": {"@type": "Place", "address": {"addressCountry": place}},
              "jobLocationType": "TELECOMMUTE"}
    if not hide:
        schema["hiringOrganization"] = {"@type": "Organization", "name": company}
    if expired:
        schema["validThrough"] = "2001-02-01"
    return (f'<html><head><script type="application/ld+json">{json.dumps(schema)}</script></head>'
            f"<body><h1>{title}</h1><p>Remote - {place}</p><p>{body}</p></body></html>")


@pytest.fixture
def employer_pages(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    seen, changes = [], {}

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        url = str(request.url)
        seen.append(url)
        content = changes.get(url, _html(request.url.host.split(".")[1].capitalize()))
        if isinstance(content, int):
            return httpx.Response(content)
        return httpx.Response(200, text=content)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return seen, changes


def _write(run_id, rows):
    path = runs.run_dir(run_id) / "agent_records.jsonl"
    runs.write_jsonl(path, rows)
    return path


def _begin(companies, *, max_pages=1000):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_pages": max_pages})
    # Send the initial hits without company hints so no verifier needs to look for boards.
    add_candidates(run_id, _write(run_id, [{"url": _row(company)["url"]} for company in companies]))
    sweep.sweep_run(run_id)
    return run_id


def _review(run_id, items):
    decisions = [{"identity_key": item["identity_key"], "evaluation": KEEP} for item in items]
    record_evaluations(run_id, _write(run_id, decisions))
    return decisions


def test_only_corroborated_extra_employer_pages_get_an_independent_review_slot(employer_pages):
    _, changes = employer_pages
    run_id = _begin([f"Foundry{i}" for i in range(24)])
    assert pending_batch(run_id, limit=30)["pending"] == 20
    initial = pending_batch(run_id, limit=30)["items"]
    assert all(item["heuristic"]["discard_reason"] == "outside_ats_allowlist" for item in initial)
    changes.update({
        _row("Fieldstone")["url"]: _html("Elsewhere"),
        _row("Fern")["url"]: _html("Fern", expired=True),
        _row("River")["url"]: _html("River", title="Piano tuner"),
        _row("Garden")["url"]: _html("Garden", place="Canada"),
        _row("Mosaic")["url"]: _html("Mosaic", hide=True),
        _row("Harbor", "repeat")["url"]: _html("Harbor", note="Another advertisement."),
    })
    extra = [_row(name) for name in ("Harbor", "Skyline", "Fieldstone", "Fern", "River", "Garden", "Mosaic")]
    extra += [{**_row("Ridge"), "title": "Chief Officer"}, _row("Harbor", "repeat")]
    out = sweep.extend_run(run_id, _write(run_id, extra))
    assert out["added"] == out["fetched"] == len(extra)
    queue = pending_batch(run_id, limit=40)["items"]
    assert queue[:20] == initial
    assert {row["company"] for row in queue[20:]} == {"Harbor", "Skyline"}
    assert out["new_for_review"] == 2
    assert all(row["heuristic"]["verdict"] == "discard" for row in queue)
    filter_run(run_id)
    assert pending_batch(run_id, limit=40)["items"] == queue
    assert finalize(run_id)["roles"] == 0


def test_recheck_only_the_selected_earlier_keeps_and_keep_original_metadata(employer_pages, capsys):
    log, changes = employer_pages
    run_id = _begin(["Harbor", "Valley", "Cliff", "Mosaic"])
    items = pending_batch(run_id)["items"]
    selected = [item for item in items if item["company"] != "Mosaic"]
    assert len(selected) == 3
    _review(run_id, selected)
    log.clear()
    changes[_row("Harbor")["url"]] = 410
    changes[_row("Cliff")["url"]] = _html("Cliff", expired=True)
    links = [_row("Harbor"), _row("Mosaic"), _row("Cliff"), _row("Skyline"),
             {"url": _row("Valley")["url"] + "?utm_source=web", "title": "Made up"}, _row("Valley")]
    args = ["run", "extend", "--run", run_id, "--from", str(_write(run_id, links)), "--recheck-keeps"]
    assert main(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rechecked"] == 3 and out["added"] == 1 and out["duplicates"] == 2
    assert out["evaluations_cleared"] == 2 and out["evaluations_retained"] == 1
    assert sorted(log) == sorted(_row(n)["url"] for n in ("Harbor", "Cliff", "Skyline", "Valley"))
    directory = runs.run_dir(run_id)
    assert len(runs.read_jsonl(directory / "candidates.jsonl")) == 5
    valley = next(p for p in runs.read_jsonl(directory / "postings.jsonl") if p["job"]["company"] == "Valley")
    assert not valley["candidate"]["hit_title"]
    assert {item["company"] for item in pending_batch(run_id)["items"]} == {"Mosaic", "Skyline"}
    assert sweep.sweep_run(run_id)["ran"] == []
    assert finalize(run_id)["roles"] == 1


def test_recheck_changed_keep_requires_fresh_read_and_a_new_verdict(employer_pages):
    _, changes = employer_pages
    run_id = _begin(["Valley"])
    [old] = _review(run_id, pending_batch(run_id)["items"])
    changes[_row("Valley")["url"]] = _html("Valley", note="New weekend shift requirement.")
    out = sweep.extend_run(run_id, _write(run_id, [_row("Valley")]), recheck_keeps=True)
    assert out["changed_for_review"] == 1 and not out["added"]
    [item] = pending_batch(run_id)["items"]
    assert "weekend" in item["body_excerpt"]
    with pytest.raises(RecordError, match="review_token"):
        record_evaluations(run_id, _write(run_id, [old]))
    record_evaluations(run_id, _write(run_id, [{**old, "review_token": item["review_token"]}]))
    assert finalize(run_id)["roles"] == 1


def test_recheck_refuses_to_promise_more_than_it_can_check(employer_pages):
    log, _ = employer_pages
    run_id = _begin(["Valley", "Harbor"], max_pages=3)
    _review(run_id, pending_batch(run_id)["items"])
    log.clear()
    with pytest.raises(ValueError, match="capacity"):
        sweep.extend_run(run_id, _write(run_id, [_row("Valley"), _row("Harbor")]), recheck_keeps=True)
    assert not log
    assert sweep.sweep_run(run_id)["extension_capacity"] == 1
    out = sweep.extend_run(run_id, _write(run_id, [_row("NewCo"), _row("Valley")]), recheck_keeps=True)
    assert out["rechecked"] == out["capped"] == 1 and not out["added"]
    assert log == [_row("Valley")["url"]]
