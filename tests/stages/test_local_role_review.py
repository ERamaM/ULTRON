"""Declared local names on observed web postings only add corroborated roles for review."""

import pytest
from employer_pages import TITLE, mock_pages
from employer_pages import page_html as _html
from employer_pages import posting as _row
from employer_pages import review as _review
from employer_pages import write_rows as _write

from ultron.profiles import store as profiles
from ultron.stages import sweep
from ultron.stages.candidates import add_candidates
from ultron.stages.evaluate import pending_batch
from ultron.stages.filter import filter_run
from ultron.stages.finalize import finalize
from ultron.storage import runs

employer_pages = pytest.fixture(mock_pages)


def _local_run(changes, examples, *, local=(), exclusions=()):
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    profile.setdefault("query_templates", {})["localized_titles"] = list(local)
    profile["criteria"]["exclusion_terms"] = list(exclusions)
    profiles.save_profile(profile, force=True)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    rows = []
    for company, observed, actual, options in examples:
        item = {**_row(company), "title": observed}
        rows.append(item)
        changes[item["url"]] = _html(company, actual, **options)
    add_candidates(run_id, _write(run_id, rows))
    sweep.sweep_run(run_id)
    return run_id


@pytest.mark.parametrize("judge", [True, False])
def test_local_role_on_a_verified_page_is_only_an_extra_review(employer_pages, judge):
    seen, changes = employer_pages
    local = "Especialista en predicción Senior"
    examples = [("Cedar", local, local, {}), ("Oak", TITLE, TITLE, {})]
    control = _local_run(changes, examples)
    original = pending_batch(control)["items"]
    assert [r["company"] for r in original] == ["Oak"]
    run_id = _local_run(changes, examples, local=[local])
    items = pending_batch(run_id)["items"]
    assert len(items) == 2 and items[0] == original[0]
    assert items[1]["title"] == local and items[1]["role_review"] is True
    assert items[1]["heuristic"]["verdict"] == "discard"
    filter_run(run_id)
    assert pending_batch(run_id)["items"] == items
    assert seen.count(_row("Cedar")["url"]) == 2
    _review(run_id, items[:2 if judge else 1])
    assert finalize(run_id)["roles"] == 1 + int(judge)


def test_local_role_requires_direct_evidence_and_respects_the_original_profile(employer_pages):
    _, changes = employer_pages
    local = "Especialista en predicción Senior"
    expired = {"expired": True}
    hidden = {"hide": True}
    foreign = {"note": "Applicants must be based in Canada."}
    examples = [
        ("Trueleaf", local, local, {}), ("Faded", local, local, expired), ("River", local, local, hidden),
        ("Maple", local, local, foreign), ("Larch", local, "Marketing Assistant", {}),
        ("Kauri", "Junior " + local, "Junior " + local, {}),
        ("Spruce", "Especialista en predicción", "Especialista en predicción", {}),
        ("Fern", "Auxiliar " + local, "Auxiliar " + local, {}),
        ("Orchid", local + "es", local + "es", {}),
    ]
    run_id = _local_run(changes, examples, local=[local, "Especialista en predicción"], exclusions=["auxiliar"])
    assert [item["company"] for item in pending_batch(run_id)["items"]] == ["Trueleaf"]
    assert finalize(run_id)["roles"] == 0


def test_initial_local_reviews_are_bounded_and_keep_the_original_exclusions(employer_pages, monkeypatch):
    from ultron.stages import filter as filter_stage

    _, changes = employer_pages
    local = "Senior Predictiemodelleur"
    monkeypatch.setattr(filter_stage, "MAX_LOCAL_REVIEWS", 2)
    examples = [(name, local, local, {}) for name in ("Maple", "Fern", "Linden", "Rose")]
    run_id = _local_run(changes, examples, local=[local])
    items = pending_batch(run_id)["items"]
    assert [r["company"] for r in items] == ["Maple", "Fern"]
    assert filter_run(run_id)["discarded"] == 2

    # A replay with a different vocabulary has to support the observed title independently.
    profile = runs.load_run(run_id)["profile_snapshot"]
    rows = runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")
    profile["query_templates"]["localized_titles"] = ["Research Associate"]
    kept, queued, rejected, _ = filter_stage.classify_postings(rows, profile, 0.4)
    assert not kept and not queued and len(rejected) == 4
    assert finalize(run_id)["roles"] == 0
