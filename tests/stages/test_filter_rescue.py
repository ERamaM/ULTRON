"""Borderline evaluator-stage discards go to the agent's ambiguous queue (bounded)."""

from __future__ import annotations

import json

import pytest
from stage_helpers import PROFILE

from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.stages import filter as filter_stage
from ultron.storage import runs


def _job(n: int, **overrides) -> dict:
    job = {
        "title": "Machine Learning Engineer",
        "company": f"Acme {n}",
        "location": "Remote EU",
        "remote_text": "Remote EU",
        "body_text": "Build LLM retrieval and evaluation pipelines in production. Applications open.",
        "apply_url": f"https://boards.greenhouse.io/acme{n}/jobs/{n}",
        "domain": "boards.greenhouse.io",
        "apply_available": True,
    }
    job.update(overrides)
    return job


def _run(jobs: list[dict]) -> str:
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = PROFILE
    runs._write_run(run_id, run)
    rows = [{"candidate": {}, "job": job, "identity_key": f"id:{n}"} for n, job in enumerate(jobs)]
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", rows)
    runs.mark_stage(run_id, "fetch")
    return run_id


def _filter(capsys, run_id: str) -> dict:
    assert main(["filter", "--run", run_id]) == 0
    return json.loads(capsys.readouterr().out)


def test_borderline_heuristic_discard_goes_to_the_agent(capsys):
    run_id = _run([_job(0)])
    out = _filter(capsys, run_id)
    d = runs.run_dir(run_id)
    assert (out["discarded"], out["ambiguous"], out["rescued_discards"]) == (0, 1, 1)
    row = runs.read_jsonl(d / "ambiguous.jsonl")[0]
    assert row["rescued_discard"] == {"reason": "seniority_not_senior", "stage": "heuristic_evaluator"}
    assert row["heuristic"]["verdict"] == "discard"
    assert row["ambiguity"] >= runs.load_run(run_id)["settings"]["llm_ambiguity_threshold"]
    assert not runs.read_jsonl(d / "discarded.jsonl")
    assert main(["evaluate", "pending", "--run", run_id]) == 0
    item = json.loads(capsys.readouterr().out)["items"][0]
    assert item["heuristic"] == {"verdict": "discard", "discard_reason": "seniority_not_senior"}


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"remote_text": "Hybrid, 3 days in office"}, "hybrid_or_not_explicit_remote"),
        ({"body_text": "Build LLM pipelines. This position has been filled."}, "expired_or_closed"),
        ({"location": "Remote - United States", "remote_text": "Remote, US only"}, "non_eu_remote"),
    ],
)
def test_discards_with_hard_evidence_stay_final(capsys, overrides, reason):
    run_id = _run([_job(0, **overrides)])
    out = _filter(capsys, run_id)
    assert (out["ambiguous"], out["rescued_discards"]) == (0, 0)
    assert [row["reason"] for row in runs.read_jsonl(runs.run_dir(run_id) / "discarded.jsonl")] == [reason]


def test_low_ambiguity_heuristic_discard_stays_final(capsys):
    run_id = _run([_job(0)])
    run = runs.load_run(run_id)
    run["settings"]["llm_ambiguity_threshold"] = 100
    runs._write_run(run_id, run)
    out = _filter(capsys, run_id)
    assert (out["discarded"], out["rescued_discards"]) == (1, 0)
    assert runs.read_jsonl(runs.run_dir(run_id) / "discarded.jsonl")[0]["stage"] == "heuristic_evaluator"


def test_rescue_is_capped_and_keeps_the_highest_scores(capsys, monkeypatch):
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 2)
    # The CET mention adds a time-zone signal, so job 3 outranks the others; ties keep file order.
    jobs = [_job(0), _job(1), _job(2), _job(3, body_text="Build LLM pipelines, CET hours. Applications open.")]
    run_id = _run(jobs)
    out = _filter(capsys, run_id)
    d = runs.run_dir(run_id)
    assert (out["ambiguous"], out["discarded"], out["rescued_discards"]) == (2, 2, 2)
    assert [row["identity_key"] for row in runs.read_jsonl(d / "ambiguous.jsonl")] == ["id:3", "id:0"]
    discarded = runs.read_jsonl(d / "discarded.jsonl")
    assert [row["identity_key"] for row in discarded] == ["id:1", "id:2"]
    assert out["discard_reasons"] == {"seniority_not_senior": 2}


def test_unevaluated_rescued_discard_is_discarded_at_finalize(capsys):
    run_id = _run([_job(0)])
    _filter(capsys, run_id)
    assert main(["finalize", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["roles"] == 0
    stage_discards = runs.read_jsonl(runs.run_dir(run_id) / "finalize_discards.jsonl")
    assert [(row["reason"], row["stage"]) for row in stage_discards] == [("seniority_not_senior", "evaluator")]


def test_agent_can_keep_a_rescued_discard(capsys, tmp_path):
    run_id = _run([_job(0)])
    _filter(capsys, run_id)
    evaluation = {"keep": True, "verdict": "keep", "is_senior": True, "is_allowed_family": True,
                  "is_full_remote": True, "eligibility": "high", "seniority_evidence": "6+ years shipping ML"}
    path = tmp_path / "ev.jsonl"
    path.write_text(json.dumps({"identity_key": "id:0", "evaluation": evaluation}) + "\n", encoding="utf-8")
    assert main(["evaluate", "record", "--run", run_id, "--from", str(path)]) == 0
    capsys.readouterr()
    assert main(["finalize", "--run", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["roles"] == 1


def test_pending_lists_rescued_discards_after_unsure_and_before_keeps(capsys):
    keep = _job(1, title="Senior Machine Learning Engineer")
    run_id = _run([keep, _job(0)])
    _filter(capsys, run_id)
    assert main(["evaluate", "pending", "--run", run_id]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert [item["heuristic"]["verdict"] for item in items] == ["discard", "keep"]


def test_a_posting_in_an_excluded_location_is_never_rescued():
    from types import SimpleNamespace

    from ultron.core.models import ExtractedJob

    result = {
        "pipeline_characterization": {"stage": "heuristic_evaluator"},
        "hard_filter": {"keep": True},
        # The evaluator reported seniority first; it never got to the location exclusion.
        "_evaluation": SimpleNamespace(open_status_ok=True, discard_category="seniority",
                                       discard_reason="seniority_not_senior"),
    }
    canada = ExtractedJob(**_job(0, location="Remote - Canada", remote_text="Remote within Canada"))
    assert filter_stage._rescuable(result, canada, ("canada",)) is False
    assert filter_stage._rescuable(result, canada, ()) is True  # no exclusion: rescued as before
    mexico = ExtractedJob(**_job(1, location="Remote - Mexico", remote_text="Remote within Mexico"))
    assert filter_stage._rescuable(result, mexico, ("canada",)) is True


def test_profile_explain_replay_reports_rescues_like_the_filter(capsys):
    from ultron.profiles import explain as profile_explain

    run_id = _run([_job(0), _job(1, remote_text="Hybrid, 3 days in office")])
    out = _filter(capsys, run_id)
    replay = profile_explain.replay_run(PROFILE, run_id)
    assert (replay["kept"], replay["ambiguous"], replay["discarded"]) == (out["kept"], out["ambiguous"], out["discarded"])
    assert replay["rescued_discards"] == out["rescued_discards"] == 1
    assert replay["changes"] == {}  # same profile, same outcomes


def test_rescue_prefers_home_places_and_gives_one_slot_per_role(capsys, monkeypatch):
    # Issue #177: rescue slots went to roles abroad (E16, C15) and to per-city copies of one role (C15).
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 2)
    jobs = [
        _job(0),  # Remote EU: names no home place
        _job(1, location="Madrid, Spain", remote_text="Remote Spain"),
        _job(1, title="Machine Learning Engineer, Barcelona", location="Barcelona, Spain", remote_text="Remote Spain",
             apply_url="https://boards.greenhouse.io/acme1/jobs/9"),  # a per-city copy of job 1
    ]
    run_id = _run(jobs)
    out = _filter(capsys, run_id)
    d = runs.run_dir(run_id)
    assert out["rescued_discards"] == 2
    assert [row["identity_key"] for row in runs.read_jsonl(d / "ambiguous.jsonl")] == ["id:1", "id:0"]
    assert [row["identity_key"] for row in runs.read_jsonl(d / "discarded.jsonl")] == ["id:2"]


def test_location_order_and_rescue_group():
    from ultron.core.models import ExtractedJob

    criteria = PROFILE["criteria"]

    def job(**fields) -> ExtractedJob:
        return ExtractedJob(**_job(0, **fields))

    assert filter_stage.location_order(job(location="Madrid, Spain", remote_text=""), criteria) == 0
    assert filter_stage.location_order(job(location="Remote EU"), criteria) == 1
    assert filter_stage.location_order(job(location="Quito, Ecuador", remote_text=""), criteria) == 2
    same = {
        filter_stage.rescue_group(job(title="Backend QA Engineer, Madrid", location="Madrid")),
        filter_stage.rescue_group(job(title="Backend QA Engineer, Berlin", location="Berlin Metropolitan Area")),
        filter_stage.rescue_group(job(title="Backend QA Engineer - Switzerland", location="Remote")),
    }
    assert len(same) == 1
    assert filter_stage.rescue_group(job(title="Frontend Engineer")) != filter_stage.rescue_group(job())


def test_rescue_group_keeps_language_symbols_and_needs_a_known_employer():
    # Codex review of #185: "C++", "C#" and "C" are different roles; unknown employers are not one company.
    from ultron.core.models import ExtractedJob

    def group(**fields):
        return filter_stage.rescue_group(ExtractedJob(**_job(0, **fields)))

    titles = {group(title=t, location="Madrid") for t in ("C++ Developer", "C# Developer", "C Developer")}
    assert len(titles) == 3
    assert group(title="C++ Developer, Madrid", location="Madrid") == group(title="C++ Developer", location="Madrid")
    assert group(company="") is None and group(company="company_not_found") is None


def test_unknown_employers_with_equal_titles_each_get_a_rescue_slot(capsys):
    run_id = _run([_job(0, company=""), _job(1, company="")])
    out = _filter(capsys, run_id)
    assert out["rescued_discards"] == 2


def test_city_only_profile_names_its_home_city():
    from ultron.core.rules.geography import names_home_place

    criteria = {"location_scope": {"preferred": ["Dublin"]}}
    assert names_home_place("Dublin, Ireland", "", criteria)
    assert not names_home_place("Cork, Ireland", "", criteria)


def test_rescue_group_keeps_specialty_words_and_needs_a_title():
    # Codex review of #185: a suffix with a country and a specialty is not a location; no title, no group.
    from ultron.core.models import ExtractedJob

    def group(**fields):
        return filter_stage.rescue_group(ExtractedJob(**_job(0, **fields)))

    assert group(title="Software Engineer - UK Payroll") != group(title="Software Engineer - UK Payments")
    assert group(title="") is None and group(title="title_not_found") is None


def test_rescue_group_is_bounded_on_a_huge_title():
    # Codex security review of #185: a crafted page title of hundreds of KB must not stall the filter.
    import time

    from ultron.core.models import ExtractedJob

    job = ExtractedJob(**_job(0, title="Engineer " + "spain switzerland payroll " * 20000))
    start = time.perf_counter()
    group = filter_stage.rescue_group(job)
    assert time.perf_counter() - start < 1.0
    assert group is not None and "spain" not in group[1]


def _candidate(n: int, company: str, title: str) -> tuple[int, float, int, dict, dict]:
    job = _job(n, company=company, title=title)
    return 0, 50.0, n, {"identity_key": f"id:{n}", "job": job}, {"identity_key": f"id:{n}"}


def test_one_employer_takes_at_most_its_share_while_others_wait(monkeypatch):
    # Issue #177 (campaign C27): one employer's office roles took 11 of 20 rescue slots.
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 4)
    monkeypatch.setattr(filter_stage, "RESCUES_PER_EMPLOYER", 2)
    candidates = [_candidate(n, "Fever", f"Manager {n}") for n in range(4)]
    candidates += [_candidate(4, "Other", "Analyst"), _candidate(5, "Third", "Controller")]
    rescued, left = filter_stage._take_rescues(candidates)
    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:1", "id:4", "id:5"]
    assert [discard["identity_key"] for discard in left] == ["id:2", "id:3"]


def test_free_slots_still_go_to_an_employers_further_roles(monkeypatch):
    # An employer with several good roles keeps them when few other employers compete.
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 4)
    monkeypatch.setattr(filter_stage, "RESCUES_PER_EMPLOYER", 2)
    candidates = [_candidate(n, "Canonical", f"Engineer {n}") for n in range(4)] + [_candidate(4, "Other", "Analyst")]
    rescued, left = filter_stage._take_rescues(candidates)
    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:1", "id:2", "id:4"]
    assert [discard["identity_key"] for discard in left] == ["id:3"]


def test_role_family_discard_needs_the_profiles_family_in_its_title(capsys):
    # Live finance runs: about 20 of 39 queue items were off-family rescues ("Business Audit Manager").
    body = "Senior role. Build LLM retrieval and evaluation pipelines in production. Applications open."
    jobs = [_job(0, title="Senior AI Security Governance Architect", body_text=body),
            _job(1, title="Senior Security Governance Architect", body_text=body)]
    run_id = _run(jobs)
    out = _filter(capsys, run_id)
    d = runs.run_dir(run_id)
    rescued = [row["identity_key"] for row in runs.read_jsonl(d / "ambiguous.jsonl") if "rescued_discard" in row]
    assert rescued == ["id:0"]
    discarded = {row["identity_key"]: row["reason"] for row in runs.read_jsonl(d / "discarded.jsonl")}
    assert discarded == {"id:1": "non_matching_role_family"}
    assert out["rescued_discards"] == 1


@pytest.mark.parametrize(("cap", "rescued_ids"), [
    (1, ["exact"]),
    (2, ["exact", "exact-later"]),
    (3, ["exact", "exact-later", "weak"]),
])
def test_zero_score_role_discard_cannot_displace_an_eligible_web_find(monkeypatch, cap, rescued_ids):
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", cap)
    profile = {"criteria": {
        "role_focus_terms": ["science teacher", "physics teacher"],
        "target_titles": ["science teacher", "physics teacher"],
        "role_ambiguity_terms": ["teacher"],
        "location_scope": {"preferred": ["England"], "eligibility_terms": ["England"]},
        "remote_policy": {"required": "any"},
    }}

    def posting(key, title, location, domain, source, body):
        return {
            "identity_key": key,
            "candidate": {"source_type": source},
            "job": {
                "title": title, "company": key, "location": location, "body_text": body,
                "domain": domain, "apply_url": f"https://{domain}/jobs/{key}", "apply_available": True,
            },
        }

    rows = [
        posting("weak", "Teacher of Computer Science", "England", "boards.greenhouse.io", "ats_api",
                "Teach this subject to secondary pupils. Applications are open."),
        posting("exact", "Science Teacher", "Example Campus", "employer.example", "web_search",
                "We are seeking a science teacher to teach secondary pupils. Applications are open."),
        posting("exact-later", "Physics Teacher", "Example Campus", "other.example", "web_search",
                "We are seeking a physics teacher to prepare lessons for secondary pupils. Applications are open."),
    ]

    kept, ambiguous, discarded, _ = filter_stage.classify_postings(rows, profile, 50)
    assert not kept
    assert [entry["identity_key"] for entry in ambiguous if "rescued_discard" in entry] == rescued_ids
    semantic_ids = {entry["identity_key"] for entry in ambiguous if "semantic_rescue" in entry}
    assert semantic_ids == ({"weak"} if cap < 3 else set())
    assert {entry["identity_key"] for entry in discarded} == {"exact", "exact-later"} - set(rescued_ids)


def test_employer_overflow_uses_the_last_ordinary_slot_before_a_zero_score_role():
    profile = {"criteria": {
        "role_focus_terms": ["science teacher", "physics teacher"],
        "target_titles": ["science teacher", "physics teacher"],
        "role_ambiguity_terms": ["teacher"],
        "location_scope": {"preferred": ["England"], "eligibility_terms": ["England"]},
        "remote_policy": {"required": "any"},
    }}

    def posting(n, **overrides):
        job = _job(n, title=f"Science Teacher, Position {n}", location="England", remote_text="",
                   body_text="Teach science to secondary pupils. Applications are open.",
                   domain="schools.example", apply_url=f"https://schools.example/jobs/{n}")
        job.update(overrides)
        return {"identity_key": f"id:{n}", "job": job, "candidate": {"source_type": "web_search"}}

    cap = filter_stage.MAX_RESCUED_DISCARDS
    employer_share = filter_stage.RESCUES_PER_EMPLOYER
    postings = [posting(n, company="Acme Schools") for n in range(employer_share + 1)]
    postings.extend(posting(n) for n in range(employer_share + 1, cap))
    weak = posting(cap, title="Teacher of Computer Science", domain="boards.greenhouse.io",
                   apply_url=f"https://boards.greenhouse.io/otherschool/jobs/{cap}",
                   body_text="Teach this subject to secondary pupils. Applications are open.")
    weak["candidate"]["source_type"] = "ats_api"

    _, ambiguous, _, _ = filter_stage.classify_postings([*postings, weak], profile, 50)
    assert [entry["identity_key"] for entry in ambiguous if "rescued_discard" in entry] == [
        f"id:{n}" for n in range(cap)
    ]
    assert [entry["identity_key"] for entry in ambiguous if "semantic_rescue" in entry] == [f"id:{cap}"]


def test_rows_without_a_home_place_take_at_most_their_share(monkeypatch):
    # Live finance runs: every rescue slot went to rows naming no home place. Home-place rows keep the full cap.
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 4)
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_AWAY_FROM_HOME", 2)
    home = [_candidate(n, f"Home {n}", "Analyst") for n in range(2)]
    away = [(1, *_candidate(n, f"Away {n}", "Analyst")[1:]) for n in range(2, 6)]
    rescued, left = filter_stage._take_rescues(home + away)
    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:1", "id:2", "id:3"]
    assert [discard["identity_key"] for discard in left] == ["id:4", "id:5"]
    only_away = [(2, *_candidate(n, f"Away {n}", "Analyst")[1:]) for n in range(4)]
    rescued, left = filter_stage._take_rescues(only_away)
    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:1"]
    assert len(left) == 2


def test_a_waiting_employer_row_also_respects_the_away_cap(monkeypatch):
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 4)
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_AWAY_FROM_HOME", 1)
    monkeypatch.setattr(filter_stage, "RESCUES_PER_EMPLOYER", 1)
    candidates = [_candidate(0, "Acme", "Analyst"), (1, *_candidate(1, "Acme", "Controller")[1:]),
                  (1, *_candidate(2, "Other", "Planner")[1:])]
    rescued, left = filter_stage._take_rescues(candidates)
    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:2"]
    assert [discard["identity_key"] for discard in left] == ["id:1"]


def test_web_finds_on_employer_sites_do_not_spend_the_away_from_home_share(monkeypatch):
    # Session ab-mat1: an employer's own "Process Engineer" page (no readable place) lost its slot because five
    # off-family role discards with no home place had already used the away-from-home share. A web find passes
    # every check but the ATS allowlist, so only the overall cap bounds it.
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_DISCARDS", 4)
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_AWAY_FROM_HOME", 1)
    role = [(1, *_candidate(n, f"Role {n}", f"Analyst {n}")[1:]) for n in range(2)]
    web = (1, *_candidate(2, "Employer", "Process Engineer")[1:])
    web[3]["rescued_discard"] = {"reason": "outside_ats_allowlist", "stage": "pre_filter"}
    rescued, left = filter_stage._take_rescues([*role, web])
    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:2"]
    assert [discard["identity_key"] for discard in left] == ["id:1"]


def test_employer_overflow_uses_the_last_away_slot_before_deferred_roles():
    away_cap = filter_stage.MAX_RESCUED_AWAY_FROM_HOME
    employer_share = filter_stage.RESCUES_PER_EMPLOYER
    primary = [
        (1, *_candidate(n, "Employer" if n <= employer_share else f"Other {n}", f"Analyst {n}")[1:])
        for n in range(away_cap)
    ]
    deferred = [
        _candidate(away_cap, "Employer", f"Analyst {employer_share}"),
        _candidate(away_cap + 1, "Local", "Analyst"),
        (1, *_candidate(away_cap + 2, "Away", "Analyst")[1:]),
    ]

    rescued, left = filter_stage._take_rescues(primary, deferred=deferred)

    assert [entry["identity_key"] for entry in rescued] == [
        *(f"id:{n}" for n in range(away_cap)), f"id:{away_cap + 1}",
    ]
    assert [entry["identity_key"] for entry in left] == [f"id:{away_cap}", f"id:{away_cap + 2}"]


def test_away_cap_rejection_does_not_claim_rescue_group(monkeypatch):
    monkeypatch.setattr(filter_stage, "MAX_RESCUED_AWAY_FROM_HOME", 1)
    cap_filler = (1, *_candidate(0, "Other", "Analyst")[1:])
    role = (1, *_candidate(1, "Employer", "Process Engineer")[1:])
    web = (1, *_candidate(2, "Employer", "Process Engineer")[1:])
    web[3]["rescued_discard"] = {"reason": "outside_ats_allowlist"}

    rescued, left = filter_stage._take_rescues([cap_filler, role, web])

    assert [entry["identity_key"] for entry in rescued] == ["id:0", "id:2"]
    assert [entry["identity_key"] for entry in left] == ["id:1"]
