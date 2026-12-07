"""Unconfirmed seed ownership reaches the published row without changing its verdict."""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from openpyxl import load_workbook
from stage_helpers import PROFILE

from ultron.cli import main
from ultron.core.ats.clients import AtsPosting
from ultron.core.models import AtsBoardSeed
from ultron.exports.html_report import export_run_to_html
from ultron.exports.web_data import build_ledger_snapshot
from ultron.exports.xlsx import export_run_to_excel
from ultron.profiles import store as profiles
from ultron.seeds.inventory import OTHER_COMPANY_SOURCE_TYPE, UNCONFIRMED_SOURCE_TYPE
from ultron.stages.discover import posting_candidate
from ultron.storage import runs
from ultron.toolkit.boards import board_dossiers, board_job, company_dossiers
from ultron.toolkit.dossier import ProfileContext
from ultron.toolkit.inspect import cache_postings, cached_postings, inspect_jobs
from ultron.toolkit.shortlist import save_shortlist

LABEL = "Unverified employer"
URL = "https://boards.greenhouse.io/acme/jobs/123"


def _seed(source_type):
    return AtsBoardSeed(seed_id="greenhouse:acme", company="Acme", ats="greenhouse", board_identifier="acme",
                        source_type=source_type)


def _posting():
    return AtsPosting(
        title="Senior Machine Learning Engineer", apply_url=URL, location="Spain", remote_hint="Remote - Spain",
        description="Build machine learning systems and LLM evaluation tools. Applications are open.",
    )


def _result(run_id):
    return json.loads((runs.run_dir(run_id) / "results.json").read_text(encoding="utf-8"))["rows"]


@pytest.mark.parametrize("source_type", [UNCONFIRMED_SOURCE_TYPE, OTHER_COMPANY_SOURCE_TYPE])
def test_sweep_marks_unconfirmed_employer_in_results_and_exports(source_type):
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    seed, posting = _seed(source_type), _posting()
    candidate = posting_candidate(seed, posting)
    assert candidate is not None
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", [{
        "identity_key": "greenhouse:acme:123",
        "candidate": candidate.model_dump(),
        "job": board_job(seed, posting).model_dump(),
    }])
    runs.mark_stage(run_id, "fetch")

    assert main(["filter", "--run", run_id]) == 0
    assert main(["finalize", "--run", run_id]) == 0
    [row] = _result(run_id)
    assert row["unverified_employer"] is True
    assert row["evaluation_verdict"] == "keep"
    assert row["company"] == "Acme"

    assert LABEL in (runs.run_dir(run_id) / "results.md").read_text(encoding="utf-8")
    report = export_run_to_html(run_id).read_text(encoding="utf-8")
    assert report.count(LABEL) == 2  # Cards and Table both display the warning.
    with closing(load_workbook(export_run_to_excel(run_id))) as workbook:
        roles = workbook["Roles (1)"]
        headings, values = list(roles.values)
        assert values[headings.index("Employer Check")] == LABEL
    [job] = build_ledger_snapshot()["jobs"]
    assert job["unverified_employer"] is True


def test_quick_uses_trusted_cache_and_does_not_read_ownership_from_submitted_rows():
    profiles.install_example()
    slug = profiles.EXAMPLE_SLUG
    seed = _seed(UNCONFIRMED_SOURCE_TYPE)
    dossiers, cache = board_dossiers(seed, [_posting()], ProfileContext(PROFILE, slug), keep_all=True)
    [candidate] = dossiers
    assert candidate["unverified_employer"] is True
    cache_postings(slug, cache)

    result = save_shortlist(slug, [
        {"id": candidate["id"], "verdict": "keep", "unverified_employer": False},
        {
            "url": "https://boards.greenhouse.io/ordinary/jobs/456", "title": "Staff Data Engineer",
            "company": "Ordinary", "verdict": "keep", "unverified_employer": True, "source_label": LABEL,
        },
    ])
    rows = {row["company"]: row for row in _result(result["run_id"])}
    assert rows["Acme"]["unverified_employer"] is True
    assert rows["Ordinary"]["unverified_employer"] is False
    jobs = {job["company"]: job for job in build_ledger_snapshot()["jobs"]}
    assert jobs["Acme"]["unverified_employer"] is True
    assert jobs["Ordinary"]["unverified_employer"] is False


def test_legacy_rows_do_not_infer_ownership_from_source_label():
    seed = _seed("manual_yaml").model_copy(update={"source_label": LABEL})
    candidate = posting_candidate(seed, _posting())
    assert candidate is not None
    assert candidate.unverified_employer is False
    legacy = candidate.model_dump(exclude={"unverified_employer"})
    assert type(candidate).model_validate(legacy).unverified_employer is False


@pytest.mark.parametrize("listed_first", [True, False])
def test_quick_cache_keeps_employer_warning_with_full_posting_evidence(listed_first):
    profiles.install_example()
    slug = profiles.EXAMPLE_SLUG
    seed = _seed(UNCONFIRMED_SOURCE_TYPE)
    _, [full] = board_dossiers(seed, [_posting()], ProfileContext(PROFILE, slug), keep_all=True)
    listed = {**full, "status": "listed"}
    del full["unverified_employer"]
    cache_postings(slug, [listed, full] if listed_first else [full, listed])

    [merged] = cached_postings(slug).values()
    assert merged["status"] == "open"
    assert merged["unverified_employer"] is True


def test_quick_marks_new_company_probe_with_unconfirmed_ownership(monkeypatch):
    monkeypatch.setattr("ultron.toolkit.boards.inventory_board", lambda _name: None)
    monkeypatch.setattr("ultron.toolkit.boards.probe_board", lambda *_args: (_seed("manual_yaml"), [_posting()], False))

    dossiers, cache, miss = company_dossiers("Acme", object(), 5, ProfileContext(PROFILE, ""))
    assert miss is None
    assert dossiers[0]["board_confirmed"] is False
    assert dossiers[0]["unverified_employer"] is True
    assert cache[0]["unverified_employer"] is True


def test_quick_uses_warned_canonical_identity_for_ats_url_alias(monkeypatch):
    profiles.install_example()
    slug = profiles.EXAMPLE_SLUG
    alias = "https://job-boards.greenhouse.io/acme/jobs/123"
    probe = _seed("manual_yaml")
    monkeypatch.setattr("ultron.toolkit.boards.inventory_board", lambda _name: None)
    monkeypatch.setattr("ultron.toolkit.boards.probe_board", lambda *_args: (probe, [_posting()], False))
    _, cache, _ = company_dossiers("Acme", object(), 5, ProfileContext(PROFILE, slug))
    cache_postings(slug, cache)

    saved = save_shortlist(slug, [
        {"url": alias, "title": _posting().title, "company": "Acme", "verdict": "keep"},
        {"url": alias.replace("/123", "/456"), "title": "Data Lead", "company": "Acme", "verdict": "keep"},
    ])
    rows = {row["title"]: row for row in _result(saved["run_id"])}
    assert rows[_posting().title]["unverified_employer"] is True
    assert rows["Data Lead"]["unverified_employer"] is False

    monkeypatch.setattr("ultron.toolkit.inspect.list_board", lambda *_args: [_posting()])
    [dossier] = inspect_jobs(slug, [alias], refresh=True)["dossiers"]
    assert dossier["unverified_employer"] is True


def test_quick_uses_trusted_application_url_alias():
    profiles.install_example()
    slug = profiles.EXAMPLE_SLUG
    seed = _seed(UNCONFIRMED_SOURCE_TYPE)
    _, [cached] = board_dossiers(seed, [_posting()], ProfileContext(PROFILE, slug), keep_all=True)
    alias = "https://careers.acme.example/jobs/123"
    cache_postings(slug, [{**cached, "application_url": alias}])

    saved = save_shortlist(slug, [{"url": alias, "title": _posting().title, "company": "Acme", "verdict": "keep"}])
    [row] = _result(saved["run_id"])
    assert row["unverified_employer"] is True
