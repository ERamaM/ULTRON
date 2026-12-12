"""Role-family discards whose title still reads as the profile's family go to the agent (bounded)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ultron.cli import main
from ultron.core import presets
from ultron.profiles import store as profiles
from ultron.stages import extension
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


@pytest.mark.parametrize(
    ("noun", "focus", "signals", "body", "unrelated"),
    [
        (
            "planner", ["demand planner", "inventory analyst", "logistics analyst"], ["supply chain", "MRP"],
            "Run supply chain forecasts and maintain MRP.", "Media Planner II",
        ),
        (
            "analyst", ["reporting analyst", "reporting specialist", "business intelligence specialist"],
            ["Tableau", "SQL"], "Maintain Tableau dashboards and write SQL queries.", "Security Analyst II",
        ),
    ],
)
def test_configured_bare_role_needs_body_and_home_evidence(noun, focus, signals, body, unrelated, capsys):
    title = f"{noun.title()} II"
    profile = {**PROFILE, "criteria": {
        "role_focus_terms": focus,
        "role_signal_terms": signals,
        "role_ambiguity_terms": [noun],
        "seniority": {"required": False, "excluded_terms": ["junior"]},
        "remote_policy": {"required": "any"},
        "location_scope": {"preferred": ["Madrid"], "eligibility_terms": ["Madrid", "Spain"]},
    }}
    entries = [
        (title, body, "Madrid, Spain"),
        (title, f"{signals[0]} expertise. Train colleagues on {signals[0]}.", "Madrid, Spain"),
        (unrelated, body, "Madrid, Spain"),
        (title, body, "Bucharest, Romania"),
        (title, body, ""),
        (title, f"{body} This position has been filled.", "Madrid, Spain"),
        (f"Junior {title}", body, "Madrid, Spain"),
        (f"{title} at Acme 7", body, "Madrid, Spain"),
        (f"{title} at Acme 8 Subsidiary", body, "Madrid, Spain"),
        (f"{unrelated} at Acme 9", body, "Madrid, Spain"),
        (f"{title} at Acme 7", body, "Madrid, Spain"),
    ]
    rows = [_row(n, name, "", body_text=text, location=location, remote_text="")
            for n, (name, text, location) in enumerate(entries)]
    rows[-1]["job"]["company"] = "Acme 7"
    kept, ambiguous, discarded, _reasons = filter_stage.classify_postings(rows, profile, NO_AMBIGUITY_RESCUE)
    assert not kept
    assert {entry["identity_key"] for entry in ambiguous} == {"id:0", "id:7"}
    assert {row["identity_key"] for row in discarded} == {f"id:{n}" for n in range(1, len(entries)) if n != 7}
    for entry in ambiguous:
        assert entry["heuristic"]["verdict"] == "discard"
        assert entry["heuristic"]["keep"] is False
        assert set(entry["semantic_rescue"]["body_terms"]) == {signal.lower() for signal in signals}

    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = profile
    runs._write_run(run_id, run)
    root = runs.run_dir(run_id)
    runs.write_jsonl(root / "postings.jsonl", rows[:1])
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["semantic_rescues"] == 1
    assert main(["finalize", "--run", run_id]) == 0
    capsys.readouterr()
    assert json.loads((root / "results.json").read_text(encoding="utf-8"))["rows"] == []


def test_a_bare_role_does_not_displace_a_title_led_rescue(monkeypatch):
    profile = {"criteria": {
        "role_focus_terms": ["demand planner", "inventory analyst", "logistics analyst"],
        "role_signal_terms": ["supply chain", "MRP"],
        "role_ambiguity_terms": ["planner"],
        "seniority": {"required": False},
        "remote_policy": {"required": "any"},
        "location_scope": {"preferred": ["Madrid"], "eligibility_terms": ["Madrid", "Spain"]},
    }}
    rows = [_row(n, title, "", body_text="Run supply chain forecasts and maintain MRP.", location="Madrid, Spain",
                 remote_text="") for n, title in enumerate(("Planner II", "Supply Chain Logistics"))]
    monkeypatch.setattr(filter_stage, "MAX_SEMANTIC_RESCUES", 1)
    _kept, ambiguous, discarded, _reasons = filter_stage.classify_postings(rows, profile, NO_AMBIGUITY_RESCUE)
    assert [entry["job"]["title"] for entry in ambiguous] == ["Supply Chain Logistics"]
    assert [entry["title"] for entry in discarded] == ["Planner II"]


def test_an_extra_title_request_leaves_existing_semantic_reviews_unchanged():
    rows = _rows(RELEVANT)
    for row in rows:
        row["candidate"] = {"source_type": "web_search", "query_bucket": "extension"}
    before = _classify(rows)
    assert len(before[1]) == len(RELEVANT)
    marked = [{**row, "role_review": True} for row in rows]
    assert _classify(marked) == before


def test_an_explicit_role_review_rechecks_eligibility_and_does_not_change_the_profile():
    criteria = {
        "target_titles": ["Goldsmith"], "role_focus_terms": ["Goldsmith"],
        "location_scope": {"preferred": ["Ireland"], "excluded_terms": ["Other Province"]},
        "remote_policy": {"required": "any"}, "seniority": {"required": False},
    }
    profile = {"criteria": criteria}
    variations = [
        {"location": "Dublin, Ireland"},
        {"location": "Other City | US"},
        {"location": "Unknown City | CA"},
        {"location": "Dublin, Ireland", "applicant_locations": "Brazil", "remote_text": "Remote"},
        {"location": "Dublin, Ireland", "applicant_locations": "Other Province"},
        {"location": "Dublin, Ireland", "body_text": "You must live in Australia to support our teams in Ireland."},
        {"location": "Dublin, Ireland", "body_text": "You must be based in Ireland to support clients in Australia."},
        {"location": "Dublin, Ireland", "body_text": "This role is open to Australian residents only.",
         "applicant_locations": "Australia"},
        {"location": "Dublin, Ireland", "body_text": "Your customers must live in Australia."},
        {"location": "Dublin, Ireland", "body_text": "You will assist clients based in Australia."},
        {"location": "Dublin, Ireland", "applicant_locations": "France | Germany | Italy | Portugal"},
        {"location": "Dublin, Ireland", "applicant_locations": "France | Germany | Italy | Ireland"},
        {"location": "Dublin, Ireland", "body_text": "You must live in France, Germany, Italy or Portugal."},
        {"location": "Dublin, Ireland", "body_text": "This role is open to Australian residents only."},
        {"location": "Dublin, Ireland", "body_text": "This role is open to Canadian or Irish residents only."},
        {"location": "Dublin, Ireland", "body_text": "This job is limited to Mexican or Austrian residents only."},
        {"location": "Dublin, Ireland", "body_text": "This role is open to French-speaking residents only."},
        {"location": "Dublin, Ireland", "body_text": "This position is open to Irish residents only."},
        {"location": "Dublin, Ireland", "body_text": "This vacancy is limited to permanent Brazilian residents only."},
        {"location": "Dublin, Ireland", "body_text": "The grant is available to Australian residents only."},
    ]
    rows = []
    for n, change in enumerate(variations):
        body = change.get("body_text", "Produce jewellery in small batches in our metals workshop.")
        row = _row(n, "Precious Metals Artisan", body)
        row["job"].update({"remote_text": "", **change,
                           "body_text": f"Applications open. {body} Prepare bespoke pieces in our workshop. Apply now."})
        row["candidate"] = {"source_type": "web_search", "query_bucket": "extension"}
        row["role_review"] = True
        rows.append(row)
    before = json.dumps(profile)
    kept, queued, rejected, reasons = filter_stage.classify_postings(rows, profile, NO_AMBIGUITY_RESCUE)
    assert {q["identity_key"] for q in queued if q.get("role_review")} == {
        "id:0", "id:6", "id:8", "id:9", "id:11", "id:14", "id:16", "id:17", "id:19",
    }
    assert not kept and len(queued) + len(rejected) == len(rows)
    assert sum(reasons.values()) == len(rejected)
    assert all(q["heuristic"]["verdict"] == "discard" for q in queued)
    assert json.dumps(profile) == before


def test_a_change_in_semantic_sort_score_alone_preserves_a_manual_verdict():
    rows = _rows(RELEVANT)
    _, original, _, _ = _classify(rows)
    _, updated, _, _ = _classify([*rows, _row(42, "Strategic Consultant", "Own the strategy practice.")])
    key = "id:2"
    assert original != updated
    assert extension._reviews(original)[key] == extension._reviews(updated)[key]
    previous = extension._reviews(original)[key]
    next(entry for entry in updated if entry["identity_key"] == key)["job"]["body_text"] += " Conditions changed."
    assert extension._reviews(updated)[key] != previous
