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
    assert not out["unrechecked_keeps"]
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


def test_a_recheck_uses_the_remaining_requests_before_any_new_employer(employer_pages):
    log, _ = employer_pages
    run_id = _begin(["Valley"])
    _review(run_id, pending_batch(run_id)["items"])
    log.clear()
    directory = runs.run_dir(run_id)
    path = directory / sweep.SWEEP_STATE_FILE
    state = json.loads(path.read_text(encoding="utf-8"))
    state["extension"]["requests"] = 2
    path.write_text(json.dumps(state), encoding="utf-8")
    out = sweep.extend_run(run_id, _write(run_id, [_row("NewCo"), _row("Valley")]), recheck_keeps=True)
    assert log == [_row("Valley")["url"]]
    assert out["requests"] == 2 and out["evaluations_retained"] == 1
    assert out["rechecked"] == 1 and out["added"] == 1


def test_a_vendor_footer_never_grants_an_employer_page_an_automatic_verdict(employer_pages):
    _, changes = employer_pages
    run_id = _begin(["Valley"])
    page = _html("Harbor").replace("</body>", '<footer><a href="https://boards.greenhouse.io/acme">Other jobs</a></footer></body>')
    changes[_row("Harbor")["url"]] = page
    sweep.extend_run(run_id, _write(run_id, [_row("Harbor")]))
    [item] = [row for row in pending_batch(run_id)["items"] if row["company"] == "Harbor"]
    assert item["heuristic"]["verdict"] == "discard"
    assert finalize(run_id)["roles"] == 0


def test_distinct_local_employer_roles_with_the_same_title_both_reach_review(employer_pages):
    _, changes = employer_pages
    run_id = _begin(["Valley"])
    extra = _row("Valley", "second")
    changes[extra["url"]] = _html("Valley", place="Madrid, Spain", note="Manage pipelines and AI models for logistics.")
    sweep.extend_run(run_id, _write(run_id, [extra]))
    assert len({row["identity_key"] for row in pending_batch(run_id)["items"]}) == 2


def test_a_redirect_target_that_denied_access_is_not_visited_again(employer_pages):
    log, _ = employer_pages
    second = _row("Harbor")["url"]

    def denied(request):
        log.append(str(request.url))
        if request.url.host == "careers.valley.example":
            return httpx.Response(302, headers={"location": second})
        return httpx.Response(403)

    http_factory.set_test_overrides(transport=httpx.MockTransport(denied))
    run_id = _begin(["Valley"])
    assert second in log
    log.clear()
    result = sweep.extend_run(run_id, _write(run_id, [_row("Harbor", "more")]))
    assert result["failed"] == 1 and not log


def test_recover_after_process_death_mid_publication_without_any_repeated_requests(employer_pages, monkeypatch, tmp_path):
    import shutil

    log, _ = employer_pages
    run_id = _begin(["Valley"])
    [accepted] = _review(run_id, pending_batch(run_id)["items"])
    directory = runs.run_dir(run_id)
    snapshot = tmp_path / "interrupted"
    record = sweep._Sweep._record_extension

    def stop(instance):
        record(instance)
        shutil.copytree(directory, snapshot, ignore=shutil.ignore_patterns("*.lock*", "*.sqlite*"))
        raise OSError("stopped")

    with monkeypatch.context() as local:
        local.setattr(sweep._Sweep, "_record_extension", stop)
        with pytest.raises(OSError, match="stopped"):
            sweep.extend_run(run_id, _write(run_id, [_row("Harbor")]))
    # Restore the exact data present on disk moments before the process would have died.
    shutil.copytree(snapshot, directory, dirs_exist_ok=True)
    log.clear()
    assert "filter" not in runs.load_run(run_id)["stages_done"]
    outcome = sweep.sweep_run(run_id)
    assert not log and not outcome["ran"]
    assert not outcome["extension_capacity"]
    [old] = runs.read_jsonl(directory / "evaluations.jsonl")
    assert old["identity_key"] == accepted["identity_key"]
    assert len(runs.read_jsonl(directory / "postings.jsonl")) == 1
    assert finalize(run_id)["roles"] == 1


def test_preview_is_local_skips_old_hits_before_cap_and_leaves_the_opportunity_intact(employer_pages, capsys):
    log, _ = employer_pages
    run_id = _begin(["Valley"])
    _review(run_id, pending_batch(run_id)["items"])
    directory = runs.run_dir(run_id)
    log.clear()
    rows = ([_row("Valley")] * 40 + [_row("Harbor"), {"url": "https://example.com/careers"}]
            + [_row(f"Powerhouse{i}") for i in range(50)])
    source = _write(run_id, rows)
    files = ("run.json", "candidates.jsonl", "evaluations.jsonl", "postings.jsonl", sweep.SWEEP_STATE_FILE)
    before = {name: (directory / name).read_bytes() for name in files}
    args = ["run", "extend", "--run", run_id, "--from", str(source), "--preview"]
    assert main(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["extension_capacity"] == len(out["selected"]) == 40
    assert out["selected"][0] == {"row": 41, "host": "careers.harbor.example", "recheck": False}
    assert [item["row"] for item in out["selected"][1:]] == list(range(43, 82))
    assert out["duplicates"] == 40 and out["listings"] == 1 and out["capped"] == 11
    assert out["requests"] == 0 and not log
    assert main([*args, "--recheck-keeps"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["selected"][0]["recheck"] and again["selected"][0]["row"] == 1
    assert not log and all((directory / name).read_bytes() == blob for name, blob in before.items())
    chosen = [rows[item["row"] - 1] for item in out["selected"][:2]]
    result = sweep.extend_run(run_id, _write(run_id, chosen))
    assert result["added"] == result["fetched"] == 2


def test_preview_omits_prior_denials_and_preserves_room_for_other_sites(employer_pages):
    log, changes = employer_pages
    changes[_row("Valley")["url"]] = 403
    run_id = _begin(["Valley"], max_pages=2)
    log.clear()
    source = _write(run_id, [_row("Valley", "second"), _row("Harbor")])
    result = sweep.extend_run(run_id, source, preview=True)
    assert result["selected"] == [{"row": 2, "host": "careers.harbor.example", "recheck": False}]
    assert result["blocked"] == 1 and not log
    with pytest.raises(ValueError, match="500"):
        sweep.extend_run(run_id, _write(run_id, [_row("Harbor")] * 501), preview=True)


def test_preview_can_be_filtered_without_visiting_or_returning_untrusted_text(employer_pages):
    log, _ = employer_pages
    run_id = _begin(["Valley"])
    log.clear()
    source = _write(run_id, [
        {"url": "https://127.0.0.1/jobs/a"}, {"url": "https://bit.ly/offer"},
        {"url": "https://careers.example.com:65539/jobs/abc"},
        {**_row("Panther"), "title": "UNTRUSTED", "query": "UNTRUSTED"},
    ])
    result = sweep.extend_run(run_id, source, preview=True)
    assert result["rejected"] == 3 and result["selected"][0]["row"] == 4
    assert "UNTRUSTED" not in json.dumps(result) and not log


@pytest.mark.parametrize("reason", ["path", "manifest", "checksum"])
def test_sweep_refuses_to_guess_when_backup_is_damaged(employer_pages, reason):
    from ultron.storage import extension_recovery

    log, _ = employer_pages
    run_id = _begin(["Valley"])
    d = runs.run_dir(run_id)
    data = runs.load_run(run_id)
    log.clear()
    previous = {"run.json": "wrong", sweep.SWEEP_STATE_FILE: "wrong"}
    data["pending_extension"] = {
        "work": "../not_a_backup" if reason == "path" else ".extend-abc",
        "previous": {} if reason == "manifest" else previous,
    }
    (d / "run.json").write_text(json.dumps(data), encoding="utf-8")
    initial = (d / "postings.jsonl").read_bytes()
    with pytest.raises(ValueError, match="extension"):
        sweep.sweep_run(run_id)
    assert not log and (d / "postings.jsonl").read_bytes() == initial
    assert (d / extension_recovery.SWEEP_STATE_FILE).exists()


def test_unsure_keeps_and_earlier_rescues_are_not_displaced_by_an_extra_review(employer_pages):
    _, changes = employer_pages
    changes[_row("Harbor")["url"]] = _html("Harbor") + " boards.greenhouse.io"
    run_id = _begin(["Harbor", "Valley"])
    before = pending_batch(run_id)["items"]
    assert {row["heuristic"]["verdict"] for row in before} == {"discard", "keep"}
    sweep.extend_run(run_id, _write(run_id, [_row("Ridge")]))
    items = pending_batch(run_id)["items"]
    assert items[:2] == before and items[-1]["company"] == "Ridge"


def test_preview_is_not_a_renewal_of_a_resumed_or_stopped_sweep(employer_pages):
    from ultron.stages import extension

    log, _ = employer_pages
    run_id = _begin(["Valley"])
    data = runs.load_run(run_id)
    log.clear()
    for flag in ("resumed", "capped", "stopped"):
        assert not extension.allowance(data, runs.run_dir(run_id), {flag: 1})
    source = _write(run_id, [_row("Ridge")])
    sweep.extend_run(run_id, source)
    log.clear()
    with pytest.raises(ValueError, match="capacity"):
        sweep.extend_run(run_id, source, preview=True)
    assert not log


def test_a_long_robots_delay_cannot_overrun_remaining_search_time(employer_pages, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from ultron.stages import extension

    class AlmostDone(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return datetime.now(tz) + timedelta(seconds=3595)

    log, _ = employer_pages
    run_id = _begin(["Valley"])
    log.clear()

    def slow(request):
        log.append(str(request.url))
        return httpx.Response(200, text="User-agent: *\nCrawl-delay: 50\n")

    http_factory.set_test_overrides(transport=httpx.MockTransport(slow))
    monkeypatch.setattr(extension, "datetime", AlmostDone)
    out = sweep.extend_run(run_id, _write(run_id, [_row("Ridge")]))
    assert out["failed"] == 1
    assert log == ["https://careers.ridge.example/robots.txt"]


@pytest.mark.parametrize("judge", [True, False])
def test_an_employer_can_use_a_different_name_for_the_requested_work(employer_pages, judge):
    seen, changes = employer_pages
    run_id = _begin(["First"])
    old = pending_batch(run_id)["items"]
    _review(run_id, old)
    title = "Senior Prediction Architect"
    extra = [{**_row(company), "title": title} for company in ("Cedar", "Maple")]
    for item in extra:
        changes[item["url"]] = _html(item["company"], title)
    extra[1]["review_role"] = True
    path = _write(run_id, extra)
    preview = sweep.extend_run(run_id, path, preview=True)
    assert [r["row"] for r in preview["selected"] if r.get("review_role")] == [2]
    result = sweep.extend_run(run_id, path)
    assert result["added"] == result["fetched"] == 2
    assert result["evaluations_retained"] == result["new_for_review"] == 1
    assert seen.count(extra[1]["url"]) == 1
    [item] = pending_batch(run_id)["items"]
    assert item["company"] == "Maple" and item["title"] == title
    assert item["heuristic"]["verdict"] == "discard"
    assert item["role_review"] is True
    filter_run(run_id)
    assert pending_batch(run_id)["items"] == [item]
    if judge:
        _review(run_id, [item])
    assert finalize(run_id)["roles"] == 1 + int(judge)


def test_a_discarded_alternative_cannot_be_promoted_on_technical_hybrid_evidence(employer_pages):
    _, changes = employer_pages
    run_id = _begin(["First"])
    _review(run_id, pending_batch(run_id)["items"])
    title = "Senior Prediction Architect"
    hit = {**_row("Maple"), "title": title, "review_role": True}
    evidence = "Fully remote role building hybrid search infrastructure."
    changes[hit["url"]] = _html("Maple", title, note=evidence)
    assert sweep.extend_run(run_id, _write(run_id, [hit]))["new_for_review"] == 1
    [item] = pending_batch(run_id)["items"]
    assert item["role_review"]
    discard = {
        **KEEP, "keep": False, "verdict": "discard", "discard_category": "remote_policy",
        "discard_reason": "hybrid_or_not_explicit_remote", "confidence": "medium", "is_full_remote": False,
        "remote_evidence": evidence,
    }
    record_evaluations(run_id, _write(run_id, [{"identity_key": item["identity_key"], "evaluation": discard}]))
    assert finalize(run_id)["roles"] == 1


@pytest.mark.parametrize("value", [1, "yes", None, [], {}, 0])
def test_review_role_is_only_a_boolean_and_cannot_be_forged_in_a_hit(employer_pages, value):
    _, _ = employer_pages
    run_id = _begin(["First"])
    with pytest.raises(ValueError, match="boolean"):
        sweep.extend_run(run_id, _write(run_id, [{**_row("Fern"), "review_role": value}]))
    batch = [{**_row("Harbor"), "role_review": True, "confirmed_extension": True, "review_role": False}]
    assert sweep.extend_run(run_id, _write(run_id, batch))["added"] == 1
    assert "role_review" not in runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")[-1]


def test_nominating_titles_obeys_its_own_cap_and_needs_a_short_exact_title(employer_pages):
    log, _ = employer_pages
    run_id = _begin(["First"])
    before = list(log)
    links = [{**_row(f"Employer{i}"), "review_role": True} for i in range(13)]
    for bad_title in [None, " ", "a" * 161, "https://example.org", "x\ny"]:
        with pytest.raises(ValueError, match="exact posting title"):
            sweep.extend_run(run_id, _write(run_id, [{**links[0], "title": bad_title}]))
    with pytest.raises(ValueError, match="12 role reviews"):
        sweep.extend_run(run_id, _write(run_id, links))
    assert len(sweep.extend_run(run_id, _write(run_id, links[:12]), preview=True)["selected"]) == 12
    assert log == before


def test_a_request_never_promotes_a_role_with_a_different_employer_title_or_a_hard_failure(employer_pages):
    _, changes = employer_pages
    run_id = _begin(["First"])
    title = "Senior Prediction Architect"
    examples = {
        "Cedar": _html("Cedar", "Senior Prediction Artist"),
        "Field": _html("Different", title),
        "Hidden": _html("Hidden", title, hide=True),
        "Closed": _html("Closed", title, expired=True),
        "Maple": _html("Maple", title, place="Canada"),
        "Dune": _html("Dune", "Junior Prediction Architect"),
        "Bluff": _html("Bluff", title, note="This role is open to US residents only."),
    }
    incoming = []
    for company, html in examples.items():
        incoming.append({**_row(company), "review_role": True,
                         "title": "Junior Prediction Architect" if company == "Dune" else title})
        changes[incoming[-1]["url"]] = html
    result = sweep.extend_run(run_id, _write(run_id, incoming))
    alternatives = [item["company"] for item in pending_batch(run_id)["items"] if item.get("role_review")]
    assert alternatives == []
    assert result["new_for_review"] == 0


@pytest.mark.parametrize(("note", "keep_for_review"), [
    ("The position is open to US residents only.", False),
    ("Our subscription service is available to US residents only.", True),
    ("This role is available to Spain residents only.", True),
    ("Applicants must reside in another office in Germany.", False),
])
def test_residence_scope_applies_to_applicants_and_not_the_employer_product(employer_pages, note, keep_for_review):
    _, changes = employer_pages
    run_id = _begin(["First"])
    title = "Senior Prediction Architect"
    hit = {**_row("Spruce"), "title": title, "review_role": True}
    changes[hit["url"]] = _html("Spruce", title, note=note)
    assert sweep.extend_run(run_id, _write(run_id, [hit]))["new_for_review"] == int(keep_for_review)
