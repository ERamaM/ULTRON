"""finalize: profile-conditioned location review of heuristic keeps (owner request of 2026-11-20)."""

from __future__ import annotations

import json

import pytest
from stage_helpers import PROFILE

from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.storage import runs

ML_BODY = "Build machine learning services, LLM evaluation and model serving. Applications are open."


def _run(capsys, postings, profile=PROFILE, verdicts=None):
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = profile
    runs._write_run(run_id, run)
    rows = []
    for index, (title, location, remote, body, *company) in enumerate(postings):
        job = {
            "title": title, "company": company[0] if company else f"Synthetic Employer {index}",
            "location": location, "remote_text": remote, "body_text": body, "apply_url": f"https://boards.greenhouse.io/example/jobs/{index}",
            "domain": "boards.greenhouse.io", "apply_available": True, "is_open_hint": True,
        }
        candidate = {
            "query_id": "", "query": "", "source_url": job["apply_url"], "normalized_url": job["apply_url"],
            "domain": "boards.greenhouse.io", "source_type": "ats_api", "source_key": "greenhouse:example",
        }
        rows.append({"candidate": candidate, "job": job, "identity_key": f"id:{index}"})
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", rows)
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    if verdicts:
        _record_agent(run_id, verdicts)
    assert main(["finalize", "--run", run_id]) == 0
    capsys.readouterr()
    payload = json.loads((runs.run_dir(run_id) / "results.json").read_text(encoding="utf-8"))
    return {row["location"]: row for row in payload["rows"]}


def _record_agent(run_id: str, verdicts: dict[str, str]) -> None:
    """Record an agent verdict (``keep`` or ``unsure``) for every queued posting, by its location."""
    folder = runs.run_dir(run_id)
    lines = []
    for entry in runs.read_jsonl(folder / "ambiguous.jsonl") + runs.read_jsonl(folder / "kept.jsonl"):
        verdict = verdicts.get(entry["job"]["location"])
        if verdict:
            lines.append(json.dumps({"identity_key": entry["identity_key"], "evaluation": {
                "keep": verdict == "keep", "verdict": verdict, "is_senior": True, "is_allowed_family": True,
                "is_full_remote": True, "eligibility": "high", "fit_signals": ["agent"]}}))
    source = folder / "agent_eval.jsonl"
    source.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    assert main(["evaluate", "record", "--run", run_id, "--from", str(source)]) == 0


def test_an_agent_unsure_limited_to_another_country_is_dropped_but_an_agent_keep_stays(capsys):
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Germany", "Remote across Germany", ML_BODY),
        ("Senior Machine Learning Engineer", "Remote - Netherlands", "Remote", ML_BODY),
        ("Senior Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY),
    ], verdicts={"Germany": "unsure", "Remote - Netherlands": "keep", "Spain": "unsure"})
    assert "Germany" not in rows  # unsure, and open only in Germany: not open to a Spain-based profile
    assert rows["Remote - Netherlands"]["evaluation_verdict"] == "keep"  # the agent answered eligibility
    assert rows["Spain"]["evaluation_verdict"] == "unsure"


def test_a_remote_posting_limited_to_another_country_needs_review(capsys):
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Germany", "Remote across Germany", ML_BODY),
        ("Senior Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY),
    ])
    assert rows["Germany"]["evaluation_verdict"] == "unsure"
    assert rows["Germany"]["eligibility"] == "unknown"
    assert "germany" in rows["Germany"]["eligibility_evidence"].lower()
    assert rows["Spain"]["evaluation_verdict"] == "keep"
    assert rows["Germany"]["match_score"] < rows["Spain"]["match_score"]


def test_a_profile_without_a_home_country_keeps_single_country_postings(capsys):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["location_scope"]["preferred"] = ["Remote EU", "Remote Europe"]
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Germany", "Remote across Germany", ML_BODY)], profile)
    assert rows["Germany"]["evaluation_verdict"] == "keep"


def test_the_body_opens_a_remote_job_but_not_an_onsite_one(capsys):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    europe = " Our teams work across Europe."
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Lyon, France", "On-site", ML_BODY + europe),
        ("Senior Machine Learning Engineer", "Berlin, Germany", "Fully remote", ML_BODY + europe),
    ], profile)
    assert rows["Lyon, France"]["evaluation_verdict"] == "unsure"
    assert "france" in rows["Lyon, France"]["eligibility_evidence"].lower()
    assert rows["Berlin, Germany"]["evaluation_verdict"] == "keep"


def test_a_us_state_licence_limits_an_onsite_job_that_names_no_country(capsys):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    licence = " Current state licensure and compliance with federal and state regulations are required."
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Riverside Campus", "On-site", ML_BODY + licence),
        ("Senior Machine Learning Engineer", "Valencia", "On-site", ML_BODY),
    ], profile)
    assert rows["Riverside Campus"]["evaluation_verdict"] == "unsure"
    assert "united states" in rows["Riverside Campus"]["eligibility_evidence"].lower()
    assert rows["Valencia"]["evaluation_verdict"] == "keep"


def test_a_remote_profile_sees_one_row_for_a_posting_listed_per_city(capsys):
    title = "Senior Machine Learning Engineer - Remote EU"
    rows = _run(capsys, [
        (title, "Madrid, Spain", "Remote within the EU", ML_BODY, "Synthetic Employer"),
        (title, "Lisbon, Portugal", "Remote within the EU", ML_BODY, "Synthetic Employer"),
    ])
    assert list(rows) == ["Madrid, Spain; Lisbon, Portugal"]


def test_an_onsite_profile_keeps_one_row_per_city(capsys):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    title = "Senior Machine Learning Engineer"
    rows = _run(capsys, [
        (title, "Madrid, Spain", "On-site", ML_BODY, "Synthetic Employer"),
        (title, "Barcelona, Spain", "On-site", ML_BODY, "Synthetic Employer"),
    ], profile)
    assert sorted(rows) == ["Barcelona, Spain", "Madrid, Spain"]

def test_a_profile_open_to_any_work_mode_gets_one_row_for_a_remote_posting_listed_per_city(capsys):
    # Live (campaign E06): one remote role listed per city took most of the slots cut by the result cap.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    title = "Senior Machine Learning Engineer"
    rows = _run(capsys, [
        (title, "Madrid, Spain", "Remote", ML_BODY, "Synthetic Employer"),
        (title, "Barcelona, Spain", "Remote", ML_BODY, "Synthetic Employer"),
    ], profile)
    assert list(rows) == ["Madrid, Spain; Barcelona, Spain"]


def test_a_bare_remote_posting_lever_places_in_the_us_is_not_shown_to_a_european_profile(capsys):
    # Live: Teamshares' US-only Lever posting, location "Remote" with country US, was shown as unsure. The
    # Lever client now names the country ("Remote, United States").
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Remote, United States", "remote", ML_BODY),
        ("Senior Machine Learning Engineer", "Remote", "remote", ML_BODY),
    ], verdicts={"Remote, United States": "unsure", "Remote": "unsure"})
    assert "Remote, United States" not in rows
    assert rows["Remote"]["evaluation_verdict"] == "unsure"


def test_a_profile_open_to_a_whole_region_keeps_an_unsure_row_limited_to_another_country(capsys):
    # Live: a materials R&D profile ("Spain, Galicia, Europe, EU", any work mode) lost an on-site role in Portugal
    # as location_limited. A plain region is somewhere the user takes jobs; "Remote EU" is not.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    profile["criteria"]["location_scope"]["preferred"] = ["Spain", "Galicia", "Europe", "EU"]
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Lousado, Braga, Portugal", "On-site", ML_BODY)],
                profile, verdicts={"Lousado, Braga, Portugal": "unsure"})
    assert rows["Lousado, Braga, Portugal"]["evaluation_verdict"] == "unsure"


@pytest.mark.parametrize(("preferred", "country", "expected"), [
    (["Spain", "Europe"], "portugal", True),
    (["Spain", "EU"], "hungary", True),
    (["Spain", "Europe"], "united states", False),  # outside the region the profile accepts
    (["Spain", "Remote EU", "Remote Europe"], "portugal", False),
    (["Brazil", "LATAM"], "united states", False),  # Codex review: a non-European region is never read as open
    (["Ireland", "Dublin"], "portugal", False),
])
def test_open_region_includes(preferred, country, expected):
    from ultron.core.rules.geography import open_region_includes

    assert open_region_includes({"location_scope": {"preferred": preferred}}, country) is expected


JUNIOR_PROFILE = {**PROFILE, "criteria": {**PROFILE["criteria"], "seniority": {
    "required": True, "preferred_terms": ["junior", "graduate", "entry level"], "excluded_terms": ["senior", "lead"]}}}


def test_a_junior_profile_drops_unsure_rows_that_ask_for_an_experienced_engineer(capsys):
    # Campaign C16: the agent left these "unsure" (unleveled, no years asked); none fit a junior profile.
    rows = _run(capsys, [
        ("Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY + " Proven experience as a backend engineer."),
        ("ML Engineer", "Remote - Spain", "Remote", ML_BODY + " We hire engineers at all levels. Proven experience helps."),
        ("Graduate Machine Learning Engineer", "Spain - Remote", "Remote", ML_BODY + " Solid experience with Python."),
    ], profile=JUNIOR_PROFILE, verdicts={"Spain": "unsure", "Remote - Spain": "unsure", "Spain - Remote": "unsure"})
    assert "Spain" not in rows
    assert rows["Remote - Spain"]["evaluation_verdict"] == "unsure"  # open to all levels
    assert rows["Spain - Remote"]["evaluation_verdict"] == "unsure"  # the title names a junior level


def test_an_optional_junior_level_does_not_discard_unsure_rows(capsys):
    # Codex review of #188: with seniority.required false the level is only a preference.
    optional = {**JUNIOR_PROFILE, "criteria": {**JUNIOR_PROFILE["criteria"], "seniority": {
        **JUNIOR_PROFILE["criteria"]["seniority"], "required": False}}}
    rows = _run(capsys, [
        ("Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY + " Proven experience as a backend engineer."),
    ], profile=optional, verdicts={"Spain": "unsure"})
    assert rows["Spain"]["evaluation_verdict"] == "unsure"


def test_a_junior_profile_drops_unsure_rows_without_an_early_career_signal(capsys):
    # Campaigns C15-C17: none of the unleveled unsure rows shown to a junior profile was valid.
    rows = _run(capsys, [
        ("Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY + " Ship models with the team."),
        ("ML Engineer", "Remote - Spain", "Remote", ML_BODY + " Open to new grads; 0-2 years of experience."),
    ], profile=JUNIOR_PROFILE, verdicts={"Spain": "unsure", "Remote - Spain": "unsure"})
    assert "Spain" not in rows
    assert rows["Remote - Spain"]["evaluation_verdict"] == "unsure"


def test_an_agent_unsure_row_limited_by_its_fields_is_dropped_even_when_the_body_names_a_region(capsys):
    # Campaign C20: "Berlin, Remote in Germany" with "teams across Europe" in the body stayed as unsure and invalid.
    body = ML_BODY + " Our teams work across Europe."
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Berlin, Remote in Germany", "Remote", body),
        ("Senior ML Engineer", "Remote, Canada; Remote, Poland", "Remote", body),
        ("Senior AI Engineer", "Remote - Spain", "Remote", body),
        ("Staff ML Engineer", "Remote", "Remote", body),
    ], verdicts={"Berlin, Remote in Germany": "unsure", "Remote, Canada; Remote, Poland": "unsure",
                 "Remote - Spain": "unsure", "Remote": "unsure"})
    assert "Berlin, Remote in Germany" not in rows
    assert "Remote, Canada; Remote, Poland" not in rows
    assert rows["Remote - Spain"]["evaluation_verdict"] == "unsure"  # names the home country
    assert rows["Remote"]["evaluation_verdict"] == "unsure"  # names no country


def test_an_agent_keep_limited_by_its_fields_is_still_shown(capsys):
    body = ML_BODY + " Our teams work across Europe."
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Berlin, Remote in Germany", "Remote", body)],
                verdicts={"Berlin, Remote in Germany": "keep"})
    assert rows["Berlin, Remote in Germany"]["evaluation_verdict"] == "keep"


def test_an_agent_unsure_row_still_gets_a_limit_the_body_adds(capsys):
    # Codex review of #199: a US payroll benefit in the body still limits a bare "Remote" row to the United States.
    body = ML_BODY + " We offer a 401(k) match and full health coverage."
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Remote", "Remote", body)],
                verdicts={"Remote": "unsure"})
    assert "Remote" not in rows


def test_finalize_publishes_a_row_whose_kept_application_link_redirected(capsys):
    # Codex review of #208: a Himalayas link that redirected to an ATS posting keys the row by the posting read in
    # the ledger, publication and the run summary alike (it used to raise KeyError and roll back publication).
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = PROFILE
    runs._write_run(run_id, run)
    posting = "https://boards.greenhouse.io/example/jobs/77"
    link = "https://hico.example/careers/apply/77?utm_source=himalayas"
    job = {"title": "Senior Machine Learning Engineer", "company": "Hico", "location": "Remote - Spain",
           "remote_text": "Remote", "body_text": ML_BODY, "apply_url": posting, "domain": "boards.greenhouse.io",
           "apply_available": True, "is_open_hint": True}
    candidate = {"query_id": "", "query": "", "source_url": posting, "normalized_url": posting,
                 "domain": "boards.greenhouse.io", "source_type": "feed:himalayas", "source_key": "",
                 "application_url": link, "listing_url": "https://himalayas.app/companies/hico/jobs/ml-engineer"}
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", [{"candidate": candidate, "job": job, "identity_key": "id:0"}])
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    assert main(["finalize", "--run", run_id]) == 0
    capsys.readouterr()
    payload = json.loads((runs.run_dir(run_id) / "results.json").read_text(encoding="utf-8"))
    [row] = payload["rows"]
    assert row["apply_url"] == link and row["is_new"] is True
