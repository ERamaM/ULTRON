"""``tools/replay_run.py`` re-runs filter + finalize over a past run without touching it."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from pathlib import Path

import pytest
import replay_run
import yaml

from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.stages import finalize as finalize_stage
from ultron.storage import runs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CORPUS = json.loads((FIXTURES / "heuristic_characterization_corpus.json").read_text(encoding="utf-8"))
PROFILE = yaml.safe_load((FIXTURES / "profiles" / "ai-ml-remote-eu.yaml").read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in CORPUS["cases"]}
IDS = ["en-positive-shape-01", "en-positive-shape-03", "en-ambiguous-shape-01", "en-negative-shape-01"]


def _finished_run(capsys, *, evaluate: bool = False, urls: dict[str, str] | None = None) -> str:
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = PROFILE
    runs._write_run(run_id, run)
    rows = []
    for cid in IDS:
        job = {**CORPUS["defaults"], **CASES[cid]["job"]}
        job["apply_url"] = (urls or {}).get(cid, f"https://boards.greenhouse.io/example/jobs/{cid}")
        candidate = {"query_id": "q1", "query": "synthetic", "source_url": job["apply_url"],
                     "normalized_url": job["apply_url"], "domain": "boards.greenhouse.io",
                     "source_type": "ats_api", "source_key": f"greenhouse:{cid}"}
        rows.append({"candidate": candidate, "job": job, "identity_key": f"id:{cid}"})
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", rows)
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    if evaluate:
        ambiguous = {a["identity_key"] for a in runs.read_jsonl(runs.run_dir(run_id) / "ambiguous.jsonl")}
        assert "id:en-ambiguous-shape-01" in ambiguous
        verdict = {"keep": False, "verdict": "discard", "discard_reason": "agent_rejected", "is_senior": True,
                   "is_allowed_family": True, "is_full_remote": True}
        runs.write_jsonl(runs.run_dir(run_id) / "evaluations.jsonl",
                         [{"identity_key": "id:en-ambiguous-shape-01", "evaluation": verdict}])
    assert main(["finalize", "--run", run_id]) == 0
    capsys.readouterr()
    return run_id


def _digest(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def test_replay_matches_the_recorded_run_and_writes_nothing(capsys):
    run_id = _finished_run(capsys)
    folder = runs.run_dir(run_id)
    home = Path(os.environ["ULTRON_HOME"])
    before, home_before = _digest(folder), sorted(p.name for p in home.rglob("*"))
    report = replay_run.replay_run(run_id)
    assert report["changed_vs_recorded"] == []
    assert report["postings"] == len(IDS)
    statuses = {key: value["replayed"] for key, value in report["identities"].items()}
    assert statuses["id:en-negative-shape-01"] == "discard"
    assert "keep" in statuses.values()
    assert _digest(folder) == before
    assert sorted(p.name for p in home.rglob("*")) == home_before
    assert os.environ["ULTRON_HOME"] == str(home)


def test_replay_ranks_postings_as_of_the_archived_run_date(monkeypatch, capsys):
    run_id = _finished_run(capsys)
    archived = runs.load_run(run_id)
    archived["created_at"] = "2026-10-14T18:45:00+00:00"
    runs._write_run(run_id, archived)
    original_rank = finalize_stage.rank_final_rows
    rank_dates = []

    def observe_rank_date(rows, **options):
        rank_dates.append(options["today"])
        return original_rank(rows, **options)

    monkeypatch.setattr(finalize_stage, "rank_final_rows", observe_rank_date)
    replay_run.replay_run(run_id)

    assert rank_dates == [date(2026, 10, 14)]


def test_recorded_agent_evaluations_are_reused_unless_disabled(capsys):
    run_id = _finished_run(capsys, evaluate=True)
    with_agent = replay_run.replay_run(run_id)
    assert with_agent["used_evaluations"] is True
    assert with_agent["changed_vs_recorded"] == []
    assert with_agent["identities"]["id:en-ambiguous-shape-01"]["replayed"] == "discard"
    without = replay_run.replay_run(run_id, use_evaluations=False)
    assert without["identities"]["id:en-ambiguous-shape-01"]["replayed"] == "unsure"
    assert without["changed_vs_recorded"] == ["id:en-ambiguous-shape-01"]
    diff = replay_run.diff_reports(with_agent, without)
    assert diff["same_run"] is True
    assert diff["transitions"] == {"discard->unsure": 1}
    assert diff["changes"][0]["identity_key"] == "id:en-ambiguous-shape-01"


def test_cli_reports_admission_changes_with_the_same_final_verdict(reports_dir, capsys, monkeypatch):
    from ultron.stages import filter as filter_stage

    run_id = _finished_run(capsys, evaluate=True)
    identity = "id:en-ambiguous-shape-01"
    folder = runs.run_dir(run_id)
    before = _digest(folder)
    assert replay_run.main(["replay", "--run", run_id, "--output", "before.json"]) == 0
    original = filter_stage.classify_postings

    def classify_with_expired_posting(rows, profile, threshold):
        changed = [
            {**row, "job": {**row["job"], "valid_through_expired": True}}
            if row["identity_key"] == identity else row
            for row in rows
        ]
        return original(changed, profile, threshold)

    monkeypatch.setattr(filter_stage, "classify_postings", classify_with_expired_posting)
    assert replay_run.main(["replay", "--run", run_id, "--output", "after.json"]) == 0
    capsys.readouterr()
    report = json.loads((reports_dir / "after.json").read_text(encoding="utf-8"))
    entry = report["identities"][identity]
    assert entry["recorded"] == entry["replayed"] == "discard"
    assert entry["recorded_filter_route"] == "ambiguous"
    assert entry["filter_route"] == "discarded"
    assert report["changed_vs_recorded"] == []
    removed = {"compared": len(IDS), "newly_admitted": [], "no_longer_admitted": [identity]}
    assert report["admission_vs_recorded"] == removed

    assert replay_run.main(["diff", "before.json", "after.json"]) == 0
    diff = json.loads(capsys.readouterr().out)
    assert diff["changed"] == 0
    assert diff["admission"] == removed
    assert replay_run.main(["diff", "after.json", "before.json"]) == 0
    diff = json.loads(capsys.readouterr().out)
    assert diff["admission"] == {"compared": len(IDS), "newly_admitted": [identity], "no_longer_admitted": []}
    assert _digest(folder) == before


def test_partial_history_proves_admission_when_a_duplicate_was_discarded(capsys):
    run_id = _finished_run(capsys)
    folder = runs.run_dir(run_id)
    identity = "id:en-ambiguous-shape-01"
    discarded = runs.read_jsonl(folder / "discarded.jsonl")
    discarded.append({"identity_key": identity, "reason": "duplicate_candidate"})
    runs.write_jsonl(folder / "discarded.jsonl", discarded)

    complete = replay_run.replay_run(run_id)
    assert complete["identities"][identity]["recorded_filter_route"] == "ambiguous"
    assert complete["identities"]["id:en-negative-shape-01"]["recorded_filter_route"] == "discarded"
    (folder / "kept.jsonl").unlink()
    before = _digest(folder)

    report = replay_run.replay_run(run_id)
    assert report["identities"][identity]["recorded_filter_route"] == "ambiguous"
    assert report["identities"]["id:en-negative-shape-01"]["recorded_filter_route"] is None
    assert report["admission_vs_recorded"]["no_longer_admitted"] == []
    assert _digest(folder) == before


def test_cli_diff_accepts_a_report_without_filter_routes(reports_dir, capsys):
    run_id = _finished_run(capsys)
    report = replay_run.replay_run(run_id)
    report.pop("admission_vs_recorded")
    for entry in report["identities"].values():
        entry.pop("recorded_filter_route")
        entry.pop("filter_route")
    identity = "id:en-negative-shape-01"
    report["identities"][identity]["replayed"] = "keep"
    reports_dir.mkdir()
    (reports_dir / "legacy.json").write_text(json.dumps(report), encoding="utf-8")
    assert replay_run.main(["replay", "--run", run_id, "--output", "current.json"]) == 0
    capsys.readouterr()

    assert replay_run.main(["diff", "legacy.json", "current.json"]) == 0
    diff = json.loads(capsys.readouterr().out)
    assert diff["transitions"] == {"keep->discard": 1}
    assert diff["admission"] == {"compared": 0, "newly_admitted": [], "no_longer_admitted": []}


def test_redacted_export_urls_still_count_as_ranked(capsys):
    fake_token = "abcdef" + "123456"  # synthetic; built at runtime so secret scanners don't flag the literal
    url = f"https://boards.greenhouse.io/example/jobs/1?gh_jid=1&access_token={fake_token}"
    run_id = _finished_run(capsys, urls={"en-positive-shape-01": url})
    exported = json.loads((runs.run_dir(run_id) / "results.json").read_text(encoding="utf-8"))["rows"]
    assert url not in {row["apply_url"] for row in exported}
    report = replay_run.replay_run(run_id)
    entry = report["identities"]["id:en-positive-shape-01"]
    assert entry["recorded"] == "ranked"
    assert entry["replayed"] == "keep" and entry["rank"] is not None
    assert report["changed_vs_recorded"] == []


def test_postings_sharing_one_url_are_mapped_once(capsys):
    shared = "https://boards.greenhouse.io/example/jobs/shared"
    run_id = _finished_run(capsys, urls={"en-positive-shape-01": shared, "en-positive-shape-03": shared})
    report = replay_run.replay_run(run_id)
    assert report["changed_vs_recorded"] == []
    pair = [report["identities"][f"id:{cid}"] for cid in ("en-positive-shape-01", "en-positive-shape-03")]
    ranks = [entry["rank"] for entry in pair if entry["replayed"] != "discard"]
    assert ranks and None not in ranks and len(set(ranks)) == len(ranks)


def test_a_run_that_stopped_after_filter_is_pending(capsys):
    profiles.install_example()
    run_id = _finished_run(capsys)
    (runs.run_dir(run_id) / "results.json").unlink()
    report = replay_run.replay_run(run_id)
    assert report["changed_vs_recorded"] == []
    assert {v["recorded"] for k, v in report["identities"].items() if k != "id:en-negative-shape-01"} == {"pending"}


def test_cli_replay_and_diff(reports_dir, capsys):
    run_id = _finished_run(capsys)
    assert replay_run.main(["replay", "--run", run_id, "--output", "a.json"]) == 0
    assert replay_run.main(["replay", "--run", run_id, "--output", "b.json"]) == 0
    capsys.readouterr()
    assert (reports_dir / "a.json").is_file() and (reports_dir / "b.json").is_file()
    assert replay_run.main(["diff", "a.json", "b.json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] == 0


@pytest.mark.parametrize("args", [
    ["replay", "--run", "not-a-run"],
    ["replay", "--run", "20990101-000000-abcdef"],
    ["replay", "--run", "../20990101-000000-abcdef"],
    ["replay", "--run", "20990101-000000-abcdef/../../x"],
])
def test_cli_rejects_invalid_or_unknown_runs(args, capsys):
    assert replay_run.main(args) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert not (Path(os.environ["ULTRON_HOME"]) / "runs" / "20990101-000000-abcdef").exists()


@pytest.mark.parametrize("name", ["../a.json", "sub/a.json", "/abs/a.json", ".."])
def test_cli_rejects_report_paths(name, capsys):
    run_id = _finished_run(capsys)
    assert replay_run.main(["replay", "--run", run_id, "--output", name]) == 2
    assert replay_run.main(["diff", name, "a.json"]) == 2
    errors = [json.loads(line)["error"] for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(errors) == 2 and all("plain file name" in error for error in errors)


def test_run_files_linked_outside_the_run_folder_are_rejected(tmp_path, capsys):
    run_id = _finished_run(capsys)
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    link = runs.run_dir(run_id) / "results.json"
    link.unlink()
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks are not available on this system")
    assert replay_run.main(["replay", "--run", run_id]) == 2
    assert "not a file inside the run folder" in json.loads(capsys.readouterr().out)["error"]


def test_a_run_without_postings_is_rejected(capsys):
    run_id = _finished_run(capsys)
    (runs.run_dir(run_id) / "postings.jsonl").unlink()
    assert replay_run.main(["replay", "--run", run_id]) == 2
    assert "required" in json.loads(capsys.readouterr().out)["error"]


def test_diff_rejects_foreign_reports(reports_dir, capsys):
    reports_dir.mkdir()
    (reports_dir / "bad.json").write_text(json.dumps({"schema_version": 7}), encoding="utf-8")
    (reports_dir / "broken.json").write_text("{", encoding="utf-8")
    assert replay_run.main(["diff", "bad.json", "bad.json"]) == 2
    assert replay_run.main(["diff", "broken.json", "bad.json"]) == 2
    capsys.readouterr()


def test_shortlist_rows_keeping_a_tracking_query_are_mapped_by_identity():
    """A feed row keeps its application link as given (with ``?utm_source=api``); its posting URL is normalized."""
    from eval_harness import assign_ranks

    from ultron.core.job_identity import canonical_job_identity

    raw = "https://feed.example.test/companies/acme/jobs/controller?utm_source=api"
    key = canonical_job_identity(raw).identity_key
    entries = [{"identity_key": key, "job": {"apply_url": "https://feed.example.test/companies/acme/jobs/controller"}}]
    outcomes = assign_ranks(entries, {}, [{"apply_url": raw, "evaluation_verdict": "keep"}])
    assert outcomes[key]["rank"] == 1
    assert outcomes[key]["verdict"] == "keep"
