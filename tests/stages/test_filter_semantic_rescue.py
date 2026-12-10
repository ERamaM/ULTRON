"""Role-family discards whose title still reads as the profile's family go to the agent (bounded)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ultron.cli import main
from ultron.core import presets
from ultron.profiles import store as profiles
from ultron.stages import filter as filter_stage
from ultron.storage import runs

PROFILE = yaml.safe_load((Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / "finance-fpna-remote-eu.yaml")
                         .read_text(encoding="utf-8"))
# A threshold no ambiguity score reaches: only the semantic recall can send a discard to the agent.
NO_AMBIGUITY_RESCUE = 101
RELEVANT = {
    "Senior Accountant": "Own the month-end close and reconciliations under IFRS and GAAP.",
    "Commercial Controlling Lead": "Lead commercial controlling: budgeting, forecasting and P&L analysis.",
    "Strategic Finance Partner": "Work with leadership on strategy.",
}
UNRELATED = {
    "Senior Backend Engineer": "Build Python APIs for budgeting and forecasting; month-end close automation.",
    "Registered Nurse": "Provide patient care in our clinic.",
    "Senior Account Executive": "Close new business deals, own the sales pipeline and quota.",
    "HR Business Partner": "Partner with managers on talent and performance reviews.",
    "Business Audit Manager": "Lead internal audits of business processes and controls.",
}


def _row(n: int, title: str, body: str, **overrides) -> dict:
    job = {
        "title": title, "company": f"Acme {n}", "location": "Remote EU", "remote_text": "Fully remote, Europe",
        "body_text": f"{body} Fully remote across Europe. Senior role, 6+ years of experience. Applications open.",
        "apply_url": f"https://boards.greenhouse.io/acme{n}/jobs/{n}", "domain": "boards.greenhouse.io",
        "apply_available": True,
    }
    job.update(overrides)
    return {"candidate": {"source_type": "ats_api"}, "identity_key": f"id:{n}", "job": job}


def _rows(cases: dict[str, str]) -> list[dict]:
    return [_row(n, title, body) for n, (title, body) in enumerate(cases.items())]


def _classify(rows: list[dict], threshold: float = NO_AMBIGUITY_RESCUE):
    return filter_stage.classify_postings(rows, PROFILE, threshold)


def test_relevant_titles_are_rescued_and_unrelated_ones_stay_discarded():
    rows = _rows({**RELEVANT, **UNRELATED})
    kept, ambiguous, discarded, reasons = _classify(rows)
    rescued = {entry["job"]["title"]: entry for entry in ambiguous}
    assert set(rescued) == set(RELEVANT)
    assert {row["title"] for row in discarded} == set(UNRELATED)
    assert len(kept) + len(ambiguous) + len(discarded) == len(rows)
    assert reasons == {"non_matching_role_family": len(UNRELATED)}
    for entry in rescued.values():
        semantic = entry["semantic_rescue"]
        assert semantic["reason"] == "non_matching_role_family"
        assert semantic["title_words"] and semantic["why"] and 0 < semantic["score"] <= 1
        assert entry["heuristic"]["verdict"] == "discard" and entry["heuristic"]["keep"] is False
        assert "rescued_discard" not in entry


def test_examples_reach_the_agent_with_the_preset_threshold():
    cases = {**RELEVANT, "Financial Director": "Lead the finance team: budgeting, forecasting and IFRS reporting."}
    threshold = presets.resolve("balanced")["llm_ambiguity_threshold"]
    _kept, ambiguous, discarded, _reasons = _classify(_rows(cases), threshold=threshold)
    assert {entry["job"]["title"] for entry in ambiguous} == set(cases)
    assert not discarded


@pytest.mark.parametrize("overrides", [
    {"remote_text": "Hybrid, 3 days in the office"},
    {"body_text": "Own the month-end close under IFRS and GAAP. This position has been filled."},
    {"location": "Remote - United States", "remote_text": "Remote, US only"},
    # Session ab-fin7: a role open only across the Americas took a slot of a European profile.
    {"location": "Americas", "remote_text": "Remote - Americas",
     "body_text": "Own the month-end close under IFRS and GAAP. Senior role, 6+ years. Applications open."},
])
def test_postings_failing_another_check_are_never_rescued(overrides):
    _kept, ambiguous, discarded, _reasons = _classify([_row(0, "Senior Accountant", RELEVANT["Senior Accountant"],
                                                            **overrides)])
    assert not ambiguous
    assert len(discarded) == 1


def test_rescues_are_capped_per_run_and_per_employer(monkeypatch):
    monkeypatch.setattr(filter_stage, "MAX_SEMANTIC_RESCUES", 3)
    titles = ["Senior Accountant", "Commercial Controlling Lead", "Strategic Finance Partner",
              "Senior Revenue Accountant"]
    one_employer = [_row(n, title, RELEVANT.get(title, "Budgeting and forecasting."), company="Same Co")
                    for n, title in enumerate(titles)]
    _kept, ambiguous, discarded, _reasons = _classify(one_employer)
    assert len(ambiguous) == filter_stage.SEMANTIC_RESCUES_PER_EMPLOYER == 2
    assert len(discarded) == len(titles) - 2

    many = [_row(n, f"{title} {n}", RELEVANT.get(title, "Budgeting and forecasting."))
            for n, title in enumerate(titles * 3)]
    _kept, ambiguous, _discarded, _reasons = _classify(many)
    assert len(ambiguous) == 3


def test_copies_of_one_role_take_one_slot():
    rows = [_row(n, "Senior Accountant", RELEVANT["Senior Accountant"], company="Same Co", location=city)
            for n, city in enumerate(("Madrid", "Barcelona"))]
    _kept, ambiguous, discarded, _reasons = _classify(rows)
    assert (len(ambiguous), len(discarded)) == (1, 1)


def test_rescues_are_deterministic_and_ranked_by_score():
    rows = _rows({**UNRELATED, **RELEVANT})
    first = _classify(rows)
    assert first == _classify(rows)
    scores = [entry["semantic_rescue"]["score"] for entry in first[1]]
    assert scores == sorted(scores, reverse=True)


def test_filter_run_reports_semantic_rescues_and_queues_them_last(capsys):
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = PROFILE
    runs._write_run(run_id, run)
    rows = [*_rows({"Senior Accountant": RELEVANT["Senior Accountant"]}),
            _row(9, "Finance Manager", "Budgeting, forecasting and IFRS reporting.")]
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", rows)
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["semantic_rescues"], out["rescued_discards"], out["discarded"]) == (1, 0, 0)
    assert main(["evaluate", "pending", "--run", run_id]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert [item["title"] for item in items] == ["Finance Manager", "Senior Accountant"]
    assert "accountant" in items[-1]["semantic_rescue"]
    assert "semantic_rescue" not in items[0]


def test_rescue_checks_count_only_postings_characterized_again(monkeypatch):
    monkeypatch.setattr(filter_stage, "MAX_SEMANTIC_CHECKS", 3)
    # Per-city copies of one role at one employer rank first and skip without a check.
    copies = [_row(n, "Senior Revenue Accountant", RELEVANT["Senior Accountant"], company="Big Co", location=city)
              for n, city in enumerate(["Madrid", "Barcelona", "Valencia", "Sevilla", "Bilbao", "Malaga"])]
    other = _row(10, "Senior Accountant", RELEVANT["Senior Accountant"], company="Small Co")
    _kept, ambiguous, _discarded, _reasons = _classify([*copies, other])
    assert {entry["job"]["company"] for entry in ambiguous} == {"Big Co", "Small Co"}


def test_a_long_company_introduction_does_not_hide_the_description():
    intro = "We are a fast-growing company that builds tools for teams around the world. " * 35
    rows = [_row(n, title, intro + body) for n, (title, body) in enumerate(RELEVANT.items())]
    _kept, ambiguous, _discarded, _reasons = _classify(rows)
    assert {entry["job"]["title"] for entry in ambiguous} == set(RELEVANT)


def test_postings_limited_to_another_country_are_not_rescued():
    row = _row(0, "Senior Accountant", RELEVANT["Senior Accountant"], location="Remote - Germany",
               remote_text="Remote within Germany only",
               body_text=f"{RELEVANT['Senior Accountant']} Remote within Germany only. Applications open.")
    _kept, ambiguous, discarded, _reasons = _classify([row])
    assert not ambiguous and len(discarded) == 1


def test_a_failed_recheck_leaves_the_posting_discarded(monkeypatch):
    monkeypatch.setattr(filter_stage, "_passes_with_title_as_role", lambda _result: False)
    _kept, ambiguous, discarded, _reasons = _classify(_rows(RELEVANT))
    assert not ambiguous and len(discarded) == len(RELEVANT)


def test_a_role_already_rescued_takes_no_semantic_slot():
    criteria = PROFILE["criteria"]
    recall = filter_stage.SemanticRecall(criteria, ["Senior Accountant"])
    job = filter_stage.ExtractedJob(**_row(0, "Senior Accountant", RELEVANT["Senior Accountant"])["job"])
    candidate = filter_stage._RoleDiscard(
        job, {}, {"identity_key": "id:0", "reason": "non_matching_role_family", "stage": "heuristic_evaluator"},
        ambiguity=lambda: 0, recheck=lambda: pytest.fail("a taken role is never checked"),
    )
    assert filter_stage.semantic_rescues([candidate], recall, criteria, [filter_stage.rescue_group(job)]) == []
