"""finalize: profile-conditioned location review of heuristic keeps (owner request of 2026-11-20)."""

from __future__ import annotations

import json

import pytest
from stage_helpers import PROFILE

from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.storage import runs

ML_BODY = "Build machine learning services, LLM evaluation and model serving. Applications are open."


def _run(capsys, postings, profile=PROFILE, verdicts=None, *, applicant_locations=""):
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
            "applicant_locations": applicant_locations,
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


def test_agent_rows_limited_to_another_country_are_dropped(capsys):
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Germany", "Remote across Germany", ML_BODY),
        ("Senior Machine Learning Engineer", "Remote - Netherlands", "Remote", ML_BODY),
        ("Senior Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY),
    ], verdicts={"Germany": "unsure", "Remote - Netherlands": "keep", "Spain": "unsure"})
    assert "Germany" not in rows  # unsure, and open only in Germany: not open to a Spain-based profile
    assert "Remote - Netherlands" not in rows  # an agent keep too (campaign C24: 6 of 6 such keeps were invalid)
    assert rows["Spain"]["evaluation_verdict"] == "unsure"


def test_company_blurb_does_not_override_country_qualified_remote_location(capsys):
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Remote, Poland", "Remote",
         ML_BODY + " Our teams work across Europe."),
        ("Senior Machine Learning Engineer", "Remote, Germany", "Remote",
         ML_BODY + " This role can be based remotely within the EU."),
    ])
    assert rows["Remote, Poland"]["evaluation_verdict"] == "unsure"
    assert rows["Remote, Germany"]["evaluation_verdict"] == "keep"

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


def test_an_agent_keep_limited_by_its_fields_is_dropped_even_when_the_body_names_a_region(capsys):
    body = ML_BODY + " Our teams work across Europe."
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Berlin, Remote in Germany", "Remote", body)],
                verdicts={"Berlin, Remote in Germany": "keep"})
    assert "Berlin, Remote in Germany" not in rows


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


def test_an_agent_keep_limited_to_a_few_other_countries_by_its_fields_is_dropped(capsys):
    # Campaign C24: 6 agent keeps were limited to countries outside the profile ("Remote - The Netherlands",
    # "Berlin, Remote in Germany") while the body's company blurb named Europe.
    body = ML_BODY + " Our teams work across Europe."
    rows = _run(capsys, [
        ("Staff Machine Learning Engineer", "Remote - The Netherlands", "Remote", body),
        ("Senior Machine Learning Engineer", "LatAm, North Macedonia, Portugal, Serbia", "Remote", body),
        ("Senior ML Engineer", "Remote - Multiple Locations; United States; Ireland; Canada; & 13 other countries",
         "Remote", body),
        ("Senior Lead ML Engineer", "London; Ireland; Amsterdam; Denmark; Italy; Sweden", "Remote", body),
        ("Senior AI Engineer", "Remote - Spain", "Remote", body),
    ], verdicts={"Remote - The Netherlands": "keep", "LatAm, North Macedonia, Portugal, Serbia": "keep",
                 "Remote - Multiple Locations; United States; Ireland; Canada; & 13 other countries": "keep",
                 "London; Ireland; Amsterdam; Denmark; Italy; Sweden": "keep", "Remote - Spain": "keep"})
    assert "Remote - The Netherlands" not in rows
    assert "LatAm, North Macedonia, Portugal, Serbia" not in rows
    # Lists of many places, or "other countries", are where an employer hires, not a limit: the agent's keep stands.
    assert rows["Remote - Multiple Locations; United States; Ireland; Canada; & 13 other countries"][
        "evaluation_verdict"] == "keep"
    assert rows["London; Ireland; Amsterdam; Denmark; Italy; Sweden"]["evaluation_verdict"] == "keep"
    assert rows["Remote - Spain"]["evaluation_verdict"] == "keep"


def test_an_agent_keep_limited_to_a_country_in_an_open_region_becomes_unsure(capsys):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["location_scope"]["preferred"] = ["Spain", "Europe"]
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Remote - Portugal", "Remote", ML_BODY)],
                profile, verdicts={"Remote - Portugal": "keep"})
    assert rows["Remote - Portugal"]["evaluation_verdict"] == "unsure"


@pytest.mark.parametrize(("location", "remote", "expected"), [
    ("Remote - Multiple Locations", "", True),
    ("United States; Canada; & 13 other countries", "", True),
    ("Germany; France; Italy; Portugal", "", True),
    ("Germany; France; Italy", "", False),
    ("Remote - The Netherlands", "Remote", False),
    ("", "", False),
])
def test_names_open_country_list(location, remote, expected):
    from ultron.core.rules.geography import names_open_country_list

    assert names_open_country_list(location, remote) is expected


def test_an_agent_keep_whose_body_says_where_the_hire_may_work_stays(capsys):
    # Campaigns C20 and C24: SEON lists "Budapest; UK - Remote" but says "This role can be based remotely within
    # the EU" (valid both times); Reddit says "work remotely from anywhere in the UK or the Netherlands" (invalid).
    rows = _run(capsys, [
        ("Senior AI & ML Engineer", "Budapest; UK - Remote", "Remote", ML_BODY + " This role can be based remotely within the EU."),
        ("Staff ML Engineer", "Remote - The Netherlands", "Remote",
         ML_BODY + " Don't live near our office? You can work remotely from anywhere in the UK or the Netherlands."),
    ], verdicts={"Budapest; UK - Remote": "keep", "Remote - The Netherlands": "keep"})
    assert rows["Budapest; UK - Remote"]["evaluation_verdict"] == "keep"
    assert "Remote - The Netherlands" not in rows


@pytest.mark.parametrize(("body", "expected"), [
    ("This role can be based remotely within the EU.", True),
    ("We are open to candidates in Spain or Portugal.", True),
    ("Candidates based anywhere in Europe are welcome.", True),
    ("You can work remotely from anywhere in the UK or the Netherlands.", False),
    ("We are a globally distributed team with engineering based in Europe and New York.", False),
    ("Helping thousands of companies worldwide stop fraud.", False),
    ("This role is remote and can be executed globally.", True),
    ("You can work remotely from anywhere in the world.", True),
    ("Fully remote team - choose where you live.", True),
    ("We're a remote-first company operating across Europe, so you can work from wherever you feel most comfortable.",
     True),
    ("You can work from wherever you like in Germany.", False),
    ("Our team operates across Europe, but you can work from wherever you like in Germany.", False),
    ("You can work from wherever you like in England.", False),
    ("Our platform enables our customers to work from wherever they want.", False),
    ("You can work from wherever you like in Spain.", True),
    ("Our products are created by a fully remote team distributed across the globe and stretching ten timezones.",
     False),
    ("Work From Anywhere: Fully remote. Choose the environment where you do your best work.", False),
    ("100% Remote, dein Setup, deine Wahl.", False),
    ("", False),
])
def test_body_states_open_eligibility(body, expected):
    from ultron.core.rules.geography import body_states_open_eligibility

    criteria = {"location_scope": {"preferred": ["Spain", "Remote EU"], "eligibility_terms": ["spain"]}}
    assert body_states_open_eligibility(body, criteria) is expected


def test_an_agent_keep_listing_a_country_in_an_open_region_is_not_dropped(capsys):
    # Codex review of #209: "Canada; Portugal" lists a country the profile's "Europe" region holds.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["location_scope"]["preferred"] = ["Spain", "Europe"]
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Canada; Portugal", "Remote", ML_BODY)],
                profile, verdicts={"Canada; Portugal": "keep"})
    assert rows["Canada; Portugal"]["evaluation_verdict"] == "unsure"


def test_spellings_of_one_country_count_once(capsys):
    # Codex review of #209: four spellings of two countries are not an open list.
    from ultron.core.rules.geography import listed_countries, names_open_country_list

    location = "Czech Republic (Czechia); Norway (Norge)"
    assert listed_countries(location) == {"czech republic", "norway"}
    assert not names_open_country_list(location)
    rows = _run(capsys, [("Senior Machine Learning Engineer", location, "Remote", ML_BODY)],
                verdicts={location: "keep"})
    assert location not in rows


def test_an_agent_keep_open_worldwide_by_its_body_stays(capsys):
    # Codex review of #209: explicit worldwide statements open a posting whose location field names one country.
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Germany", "Remote", ML_BODY + " This role is remote and can be executed globally."),
        ("Senior ML Engineer", "Poland", "Remote", ML_BODY + " You can work remotely from anywhere in the world."),
    ], verdicts={"Germany": "keep", "Poland": "keep"})
    assert rows["Germany"]["evaluation_verdict"] == "keep"
    assert rows["Poland"]["evaluation_verdict"] == "keep"


def test_an_agent_keep_listing_a_city_in_an_open_region_is_not_dropped(capsys):
    # Codex review of #209: "Canada; Paris" lists a city in France, which the profile's "Europe" region holds.
    from ultron.core.rules.geography import listed_countries

    assert listed_countries("Canada; Paris") == {"canada", "france"}
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    profile["criteria"]["location_scope"]["preferred"] = ["Spain", "Europe"]
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Canada; Paris", "On-site", ML_BODY)],
                profile, verdicts={"Canada; Paris": "keep"})
    assert rows["Canada; Paris"]["evaluation_verdict"] == "unsure"


def test_a_senior_profile_drops_untitled_rows_asking_only_mid_level_years(capsys):
    # Campaign C24 and six earlier labelled runs: 21 such rows, 13 invalid, 8 uncertain, none valid.
    rows = _run(capsys, [
        ("AI Engineer", "Remote - Spain", "Remote", ML_BODY + " 4+ years of backend engineering."),
        ("Machine Learning Engineer", "Spain", "Remote - Spain", ML_BODY + " Entre 3 y 5 años de experiencia."),
        ("Senior ML Engineer", "Spain - Remote", "Remote", ML_BODY + " 4+ years of backend engineering."),
        ("ML Engineer", "Remote", "Remote", ML_BODY + " 7+ years of experience."),
    ], verdicts={"Remote - Spain": "keep", "Spain": "unsure", "Spain - Remote": "keep", "Remote": "keep"})
    assert "Remote - Spain" not in rows and "Spain" not in rows
    assert rows["Spain - Remote"]["evaluation_verdict"] == "keep"
    assert rows["Remote"]["evaluation_verdict"] == "keep"


def test_an_optional_senior_level_keeps_mid_level_rows(capsys):
    optional = json.loads(json.dumps(PROFILE))
    optional["criteria"]["seniority"]["required"] = False
    rows = _run(capsys, [("AI Engineer", "Remote - Spain", "Remote", ML_BODY + " 4+ years of backend engineering.")],
                optional, verdicts={"Remote - Spain": "keep"})
    assert rows["Remote - Spain"]["evaluation_verdict"] == "keep"


def test_a_mid_level_profile_keeps_rows_asking_mid_level_years(capsys):
    # Codex review of #210: only a senior-only profile drops untitled mid-level rows.
    mid = json.loads(json.dumps(PROFILE))
    mid["criteria"]["seniority"] = {"required": True, "preferred_terms": ["mid", "intermediate"], "excluded_terms": []}
    rows = _run(capsys, [("ML Engineer", "Remote - Spain", "Remote", ML_BODY + " 3+ years of experience.")],
                mid, verdicts={"Remote - Spain": "keep"})
    assert rows["Remote - Spain"]["evaluation_verdict"] == "keep"


def test_agent_rows_whose_body_leaves_the_place_to_the_hire_stay(capsys):
    # Campaigns C26 and C27: a per-country location field ("Munich | Germany", "Germany (Remote)") with a body that
    # leaves the place to the hire. An explicit "Germany Only" field, or a blurb naming Europe, is still limited.
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Munich | Germany", "Remote",
         ML_BODY + " Fully remote team - choose where you live."),
        ("Senior ML Engineer", "Germany (Remote)", "Remote",
         ML_BODY + " We're a remote-first company operating across Europe, so you can work from wherever you feel"
                   " most comfortable."),
        ("Staff ML Engineer", "Remote - Germany Only", "Remote", ML_BODY + " 100% Remote. Our teams work across Europe."),
    ], verdicts={"Munich | Germany": "keep", "Germany (Remote)": "unsure", "Remote - Germany Only": "unsure"})
    assert rows["Munich | Germany"]["evaluation_verdict"] == "keep"
    assert rows["Germany (Remote)"]["evaluation_verdict"] == "unsure"
    assert "Remote - Germany Only" not in rows


def test_a_location_limit_names_every_listed_country(capsys):
    # Campaign C26: "United Kingdom; Portugal" was reported as "limited to portugal".
    rows = _run(capsys, [("Senior Machine Learning Engineer", "United Kingdom; Portugal", "Remote", ML_BODY)],
                verdicts={"United Kingdom; Portugal": "keep"})
    assert rows == {}
    [run_id] = [run["run_id"] for run in runs.list_runs()]
    details = [d["detail"] for d in runs.read_jsonl(runs.run_dir(run_id) / "finalize_discards.jsonl")
               if d["reason"] == "location_limited"]
    assert details == ["limited to portugal, united kingdom"]


def test_a_structured_country_requirement_with_a_worldwide_blurb_stays_limited():
    # Campaign C27: a posting whose structured location requirement names Norway, with a company blurb about a team
    # "distributed across the globe", is limited to Norway for a Spain-based profile.
    from ultron.core.rules.geography import (
        body_states_open_eligibility,
        other_country_restriction,
        restricted_countries_label,
    )

    criteria = PROFILE["criteria"]
    remote = "Remote | NO | Remote | Norway | Fully remote"
    body = ML_BODY + " Our products are created by a fully remote team distributed across the globe."
    limited_to = other_country_restriction("Remote", remote, criteria, body, body_lifts=False)
    assert limited_to == "norway"
    assert not body_states_open_eligibility(body, criteria)
    assert restricted_countries_label(limited_to, "Remote", remote) == "norway"


def test_an_agent_unsure_on_site_row_in_another_country_stays_dropped(capsys):
    # Codex review of #221: hiring globally does not make an on-site role in France doable from Spain.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    body = ML_BODY + " This is an on-site position in France. We hire globally."
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Lyon, France", "On-site", body),
        ("Senior Machine Learning Engineer", "Madrid, Spain", "On-site", body),
    ], profile, verdicts={"Lyon, France": "unsure", "Madrid, Spain": "unsure"})
    assert "Lyon, France" not in rows
    assert rows["Madrid, Spain"]["evaluation_verdict"] == "unsure"


@pytest.mark.parametrize(("description", "expected"), [
    ("This role can be based remotely within the EU.", "Location evidence conflicts"),
    ("Location: Remote (Europe or US East Coast)", "Location evidence conflicts"),
    ("Our team works with clients worldwide.", "Structured applicant locations"),
    ("This role can be based remotely in the Netherlands.", "Structured applicant locations"),
])
def test_export_surfaces_structured_applicant_locations(capsys, description, expected):
    rows = _run(
        capsys, [("Senior Machine Learning Engineer", "Netherlands", "Remote", ML_BODY + "\n" + description)],
        applicant_locations="Netherlands",
    )
    assert f"{expected}:" in rows["Netherlands"]["eligibility_evidence"]
    assert "Netherlands" in rows["Netherlands"]["eligibility_evidence"]


def test_agent_unsure_rows_with_incompatible_locations_stay_out_of_export(capsys):
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Munich", "Munich",
         ML_BODY + "\n5 days of emergency leave, 100% remote work option during pregnancy and phased return to work"),
        ("Senior Machine Learning Engineer", "Hong Kong, Hong Kong SAR", "",
         ML_BODY + "\nAre you eligible to work in the location this job post is posted in?"),
        ("Senior Machine Learning Engineer", "", "", ML_BODY),
        ("Senior Machine Learning Engineer", "Berlin", "Fully remote",
         ML_BODY + "\nThis role can be based remotely within the EU."),
    ], verdicts={"Munich": "unsure", "Hong Kong, Hong Kong SAR": "unsure", "": "unsure", "Berlin": "unsure"})
    assert "Munich" not in rows
    assert "Hong Kong, Hong Kong SAR" not in rows
    assert len(rows) == 2
    assert rows["Berlin"]["evaluation_verdict"] == "unsure"


GERMAN = " You are fluent in English and German (written and spoken)."


@pytest.mark.parametrize(("preferred", "spoken", "extra", "expected"), [
    (["Spain", "Remote EU"], None, GERMAN, "unsure"),  # campaign ab-fin3: a profile in Spain naming no languages
    (["Spain", "Remote EU"], None, " You are fluent in English and Spanish.", "keep"),  # the market's language
    (["Spain", "Remote EU"], None, "", "keep"),
    (["Spain", "Remote EU"], ["en", "de"], GERMAN, "keep"),  # a confirmed list decides through the hard filter
    # A/B session ab-fin6: a profile naming no languages kept "Fluent in French, English" (Deblock). Every such
    # profile is checked now, even when none of its markets has a known language.
    (["Spain", "Remote EU"], None, "\n- Fluent in French, English", "unsure"),
    (["Netherlands", "Remote EU"], None, " You are fluent in English and Dutch.", "unsure"),
    (["Remote EU"], None, GERMAN, "unsure"),
    (["Remote EU"], None, "\n- Fluent in English", "keep"),
])
def test_an_agent_keep_requiring_a_language_the_profile_does_not_name_becomes_unsure(
    capsys, preferred, spoken, extra, expected,
):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["location_scope"]["preferred"] = preferred
    profile["criteria"]["location_scope"]["eligibility_terms"] = [term.lower() for term in preferred]
    profile.setdefault("query_templates", {})["languages"] = ["en"]  # search languages are not spoken languages
    if spoken:
        profile["criteria"]["spoken_languages"] = spoken
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Remote - Europe", "Remote", ML_BODY + extra)],
                profile, verdicts={"Remote - Europe": "keep"})
    assert rows["Remote - Europe"]["evaluation_verdict"] == expected
    if expected == "unsure":
        assert "; profile languages unknown" in rows["Remote - Europe"]["eligibility_evidence"]
    if "French" in extra:
        assert "requires French; profile languages unknown" in rows["Remote - Europe"]["eligibility_evidence"]


def test_agent_keeps_in_a_city_named_with_city_or_a_country_code_are_dropped(capsys):
    # Session ab-mat1: "Taipei City" and "Mohali, IND" resolved to no country, so agent keeps there were not limited.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Taipei City", "On-site", ML_BODY),
        ("Senior Machine Learning Engineer", "Mohali, IND", "On-site", ML_BODY),
        ("Senior Machine Learning Engineer", "Madrid, Spain", "On-site", ML_BODY),
    ], profile, verdicts={"Taipei City": "keep", "Mohali, IND": "keep", "Madrid, Spain": "keep"})
    assert "Taipei City" not in rows
    assert "Mohali, IND" not in rows
    assert rows["Madrid, Spain"]["evaluation_verdict"] == "keep"


def test_unjudged_keeps_whose_fields_limit_them_to_another_country_need_review(capsys):
    # A/B session fs1: heuristic keeps in Poland, Greece, Slovakia and Warsaw stayed confident keeps because a
    # company blurb ("distributed across the globe", "a leading European company") or "distributed team" in the
    # body lifted the limit their location fields set.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    blurb = " We are a leading European company, proudly distributed across the globe."
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Poland", "Remote Poland", ML_BODY + blurb),
        ("Senior Machine Learning Engineer", "Athens, Attica, Greece", "Remote Athens, Attica, Greece", ML_BODY + blurb),
        ("Senior Machine Learning Engineer", "Slovakia", "Slovakia",
         ML_BODY + " Work from one of our Central European offices or from home." + blurb),
        ("Senior Machine Learning Engineer", "Warsaw", "Warsaw", ML_BODY + " You join a distributed team."),
        ("Senior Machine Learning Engineer", "Berlin, Germany", "Fully remote", ML_BODY + blurb),
        ("Senior Machine Learning Engineer", "Germany", "Remote Germany",
         ML_BODY + " This role can be based remotely within the EU."),
    ], profile)
    for place in ("Poland", "Athens, Attica, Greece", "Slovakia", "Warsaw"):
        assert rows[place]["evaluation_verdict"] == "unsure", place
        assert rows[place]["eligibility"] == "unknown", place
        assert "location limited to" in rows[place]["eligibility_evidence"], place
    assert rows["Berlin, Germany"]["evaluation_verdict"] == "keep"  # fully remote, no country in its remote field
    assert rows["Germany"]["evaluation_verdict"] == "keep"  # a sentence about where the hire may work opens it


def test_a_company_presence_sentence_is_no_eligibility_evidence(capsys):
    # A/B session fs1: a Dublin row was "remote_spain"/"confirmed" from "we have a presence in ... Spain" and a Milan
    # row "confirmed" from "we're expanding to help millions more drivers in the UK and Spain".
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Dublin, Ireland", "Dublin, Ireland",
         ML_BODY + " In Europe, we have a presence in Dublin, Germany, France, Spain and Italy currently."),
        ("Senior Machine Learning Engineer", "Milan", "Remote",
         ML_BODY + " And now we’re expanding to help millions more drivers in the UK and Spain."),
        ("Senior Machine Learning Engineer", "Valencia", "Remote - Spain", ML_BODY),
        ("Senior Machine Learning Engineer", "Germany", "Remote", ML_BODY + " We have offices in Berlin and Madrid."),
    ], profile)
    assert rows["Germany"]["evaluation_verdict"] == "unsure"  # the offices sentence no longer lifts the limit
    for place, phrase in (("Dublin, Ireland", "presence"), ("Milan", "expanding")):
        assert rows[place]["eligibility"] != "confirmed", place
        assert rows[place]["remote_policy"] != "remote_spain", place
        assert phrase not in rows[place]["eligibility_evidence"], place
        assert rows[place]["match_score"] < rows["Valencia"]["match_score"], place
    assert rows["Valencia"]["eligibility"] == "confirmed"


def test_an_agent_keep_whose_presence_sentence_also_opens_the_eu_stays(capsys):
    # Codex review of #266: "Headquartered in Berlin, employees can work remotely from anywhere in the EU" was dropped
    # whole as company background, so the agent keep stayed limited to Germany and was discarded.
    body = ML_BODY + " Headquartered in Berlin, employees can work remotely from anywhere in the EU."
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Germany", "Remote Germany", body)],
                verdicts={"Germany": "keep"})
    assert rows["Germany"]["evaluation_verdict"] == "keep"


def test_an_unjudged_keep_whose_title_states_remote_is_not_confined_to_its_city(capsys):
    # Codex review of #266: "(Remote, EU)" in the title with only "Warsaw" in the location fields was limited to Poland.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    rows = _run(capsys, [("Senior Machine Learning Engineer (Remote, EU)", "Warsaw", "Warsaw",
                          ML_BODY + " This is a fully remote position.")], profile)
    assert rows["Warsaw"]["evaluation_verdict"] == "keep"
    assert "location limited" not in rows["Warsaw"]["eligibility_evidence"]


def test_unjudged_keeps_whose_fields_name_one_other_country_in_another_spelling_need_review(capsys):
    # A/B session fs2: "Germany - Berlin" with the remote tag "#RemoteGermany" and a "work anywhere company" blurb,
    # and a hybrid role "Anywhere in France", stayed confident keeps for a profile in Spain.
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    blurb = " As a work anywhere company, we serve customers across North America, Europe and Asia."
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Germany - Berlin", "Remote | #RemoteGermany | remote | remote",
         ML_BODY + blurb),
        ("Senior ML Engineer", "Anywhere in France", "Hybrid", ML_BODY),
        ("Staff ML Engineer", "Anywhere in France, Belgium, Spain", "Hybrid", ML_BODY),
    ], profile)
    for place in ("Germany - Berlin", "Anywhere in France"):
        assert rows[place]["evaluation_verdict"] == "unsure", place
        assert "location limited to" in rows[place]["eligibility_evidence"], place
    assert rows["Anywhere in France, Belgium, Spain"]["evaluation_verdict"] == "keep"


@pytest.mark.parametrize(("sentence", "expected"), [
    # A/B session fs2: structured applicant locations naming only Germany, and a body saying the role "can be located
    # anywhere the company has a hiring presence", stayed a confident keep for a profile in Spain.
    (" This role can be located anywhere the company has a hiring presence.", "unsure"),
    (" This role can be based remotely within the EU.", "keep"),
])
def test_an_unjudged_keep_is_held_to_its_structured_applicant_locations(capsys, sentence, expected):
    rows = _run(capsys, [("Senior Machine Learning Engineer", "Germany", "Remote", ML_BODY + sentence)],
                applicant_locations="Germany")
    assert rows["Germany"]["evaluation_verdict"] == expected


def test_finalize_confirms_a_structured_home_city_without_inventing_remote(capsys):
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    profile["criteria"]["location_scope"] = {"preferred": ["Germany", "Remote Europe"], "eligibility_terms": []}
    rows = _run(capsys, [
        ("Senior Machine Learning Engineer", "Munich", "On-site", ML_BODY),
        ("Senior Machine Learning Engineer", "Paris; Munich", "Hybrid", ML_BODY),
        ("Senior Machine Learning Engineer", "Vienna", "On-site", ML_BODY + " Our team is based in Munich."),
    ], profile)
    for place in ("Munich", "Paris; Munich"):
        assert rows[place]["eligibility"] == "confirmed"
        assert rows[place]["remote_policy"] == "unknown"
        assert "Munich" in rows[place]["eligibility_evidence"]
    assert rows["Vienna"]["eligibility"] != "confirmed"
