"""finalize: an on-site profile sees at most a few rows of one requisition listed per city (A/B session rn1).

A nursing agency listed one job in 28 towns, each its own posting with the same text bar the town: 28 rows of the
shortlist. Each city stays a job of its own for an on-site profile, but only the best-ranked few are rows; the first
lists the other towns.
"""

from __future__ import annotations

import json

from stage_helpers import PROFILE

from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.stages.posting_copies import MAX_REQUISITION_COPIES, cap_requisition_copies
from ultron.storage import runs

BODY = (
    "Build machine learning services, LLM evaluation and model serving for our clinics in {city}. "
    "You will own the training pipelines, the feature store and the online inference stack, and work with "
    "product, data and platform teams to ship models that help clinicians every day. We look for senior "
    "engineers with years of production experience in Python, distributed systems and model monitoring. "
    "We offer a competitive salary, a pension plan, private health cover and a learning budget. "
    "Applications are open and we review them every week."
)
CITIES = ["Madrid", "Barcelona", "Valencia", "Sevilla", "Bilbao", "Malaga"]


def _finalize(capsys, postings, profile) -> tuple[list[dict], list[dict]]:
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = profile
    runs._write_run(run_id, run)
    rows = []
    for index, (title, city, company) in enumerate(postings):
        url = f"https://boards.greenhouse.io/example/jobs/{index}"
        job = {"title": title, "company": company, "location": city, "remote_text": "On-site",
               "body_text": BODY.format(city=city), "apply_url": url, "domain": "boards.greenhouse.io",
               "apply_available": True, "is_open_hint": True}
        candidate = {"query_id": "", "query": "", "source_url": url, "normalized_url": url,
                     "domain": "boards.greenhouse.io", "source_type": "ats_api", "source_key": "greenhouse:example"}
        rows.append({"candidate": candidate, "job": job, "identity_key": f"greenhouse:example:{index}"})
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", rows)
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    assert main(["finalize", "--run", run_id]) == 0
    capsys.readouterr()
    payload = json.loads((runs.run_dir(run_id) / "results.json").read_text(encoding="utf-8"))
    return payload["rows"], runs.read_jsonl(runs.run_dir(run_id) / "finalize_discards.jsonl")


def _onsite_profile() -> dict:
    profile = json.loads(json.dumps(PROFILE))
    profile["criteria"]["remote_policy"] = {"required": "any"}
    profile["criteria"]["location_scope"]["preferred"] = ["Spain"]
    return profile


def test_an_onsite_profile_keeps_the_best_few_copies_and_lists_the_other_cities(capsys):
    title = "Senior Machine Learning Engineer"
    rows, discards = _finalize(capsys, [(title, city, "Synthetic Clinics") for city in CITIES], _onsite_profile())
    assert len(rows) == MAX_REQUISITION_COPIES
    first = rows[0]["location"]
    dropped = [d for d in discards if d["reason"] == "duplicate_role" and "requisition" in d["detail"]]
    assert len(dropped) == len(CITIES) - MAX_REQUISITION_COPIES
    assert all(d["location"] in first for d in dropped)  # the first row lists every other town


def test_other_titles_or_employers_are_never_capped(capsys):
    postings = [("Senior Machine Learning Engineer", city, f"Clinic {index}") for index, city in enumerate(CITIES)]
    rows, _discards = _finalize(capsys, postings, _onsite_profile())
    assert len(rows) == len(CITIES)


def test_cap_keeps_rows_without_a_key_and_the_first_of_each_group():
    rows = ["a1", "b1", "a2", "x", "a3", "y", "a4", "b2"]
    kept, dropped = cap_requisition_copies(rows, lambda row: row[0] if row[0] in "ab" else None, 2)
    assert kept == ["a1", "b1", "a2", "x", "y", "b2"]
    assert dropped == [("a3", "a1"), ("a4", "a1")]


# A/B session ab-fs2: one employer listed "Software Engineer, AI Data - <city>, <country>" in 35 cities, each with
# the location "Remote" and the city in its text, and took 31 rows of a 250-row shortlist: the city in the title kept
# the copies apart.
def test_copies_that_name_their_city_in_the_title_share_one_requisition():
    from ultron.stages.posting_copies import requisition_key

    def job(city: str, country: str) -> dict:
        return {"title": f"Software Engineer, AI Data - {city}, {country}", "company": "Acme", "location": "Remote",
                "body_text": f"Software Engineer, AI Data - {city}, {country}\n" + BODY.format(city=city)}

    keys = {requisition_key(f"greenhouse:acme:{n}", job(city, country))
            for n, (city, country) in enumerate([("Aarhus", "Denmark"), ("Berlin", "Germany"), ("Braga", "Portugal")])}
    assert len(keys) == 1 and None not in keys
    other = requisition_key("greenhouse:acme:9", {**job("Berlin", "Germany"),
                                                  "title": "Software Engineer, AI Data - Platform"})
    assert other not in keys


# Session ab-fs2: each country's copy stated its own pay range ("Salary range for this role is: 30,000-120,000
# USD/Year"), and the copies are still one requisition.
def test_copies_with_their_own_country_pay_range_share_one_requisition():
    from ultron.stages.posting_copies import requisition_key

    def job(city: str, country: str, pay: str) -> dict:
        return {"title": f"Software Engineer, AI Data - {city}, {country}", "company": "Acme", "location": "Remote",
                "body_text": f"{BODY.format(city=city)}\n5+ years of professional software engineering experience.\n"
                             f"Salary range for this role is: {pay}/Year + Bonus + Stock depending on experience."}

    copies = [("Aarhus", "Denmark", "30,000-120,000 USD"), ("Antwerp", "Belgium", "30,000-100,000 USD"),
              ("Athens", "Greece", "30,000-55,000 USD"), ("Berlin", "Germany", "€40k - €90k")]
    keys = {requisition_key(f"greenhouse:acme:{n}", job(*copy)) for n, copy in enumerate(copies)}
    assert len(keys) == 1 and None not in keys


# Codex review, round 3: an experience requirement is no pay figure. Two "Software Engineer" postings asking for
# "3+ years" and "8+ years" are two jobs, not per-city copies of one.
def test_postings_asking_for_other_experience_are_other_requisitions():
    from ultron.stages.posting_copies import requisition_key

    def job(years: str) -> dict:
        return {"title": "Software Engineer", "company": "Acme", "location": "Remote",
                "body_text": f"{BODY.format(city='Madrid')}\n{years} years of professional experience in Python."}

    assert requisition_key("greenhouse:acme:1", job("3+")) != requisition_key("greenhouse:acme:2", job("8+"))
    assert requisition_key("greenhouse:acme:1", job("3+")) is not None
