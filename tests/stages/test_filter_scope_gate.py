"""Rows the agent would review but finalize drops for their place never take an agent slot (session ab-bk1)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ultron.core.rules.region_countries import names_only_emea_regions_outside_scope
from ultron.stages import filter as filter_stage

PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / "backend-latam.yaml").read_text(encoding="utf-8")
)


def _row(n: int, location: str, remote_text: str) -> dict:
    job = {
        "title": "Senior Backend Engineer",
        "company": f"Acme {n}",
        "location": location,
        "remote_text": remote_text,
        "body_text": "Fully remote role. Build PostgreSQL-backed APIs and distributed systems. Applications open.",
        "apply_url": f"https://boards.greenhouse.io/acme{n}/jobs/{n}",
        "domain": "boards.greenhouse.io",
        "apply_available": True,
    }
    return {"candidate": {}, "job": job, "identity_key": f"id:{n}"}


@pytest.mark.parametrize(("location", "remote_text"), [
    ("Remote - USA", "Remote - USA"),
    ("Remote Canada", "Remote Canada"),
    ("Remote Poland", "Remote Poland"),
    ("Home based - EMEA", "Home based - EMEA"),
    ("Europe", "Remote"),
])
def test_off_region_remote_rows_are_discarded_before_the_agent_queue(location, remote_text):
    _kept, ambiguous, discarded, reasons = filter_stage.classify_postings(
        [_row(0, location, remote_text)], PROFILE, 0)
    assert ambiguous == []
    assert [row["reason"] for row in discarded] == [filter_stage.SCOPE_DISCARD_REASON]
    assert discarded[0]["stage"] == "hard_filter"
    assert reasons[filter_stage.SCOPE_DISCARD_REASON] == 1


@pytest.mark.parametrize(("location", "remote_text"), [
    ("Remote - LATAM", "Remote - LATAM"),
    ("Brazil", "Remote"),
    ("Home Based - Americas; Home based - EMEA", "Remote"),
    ("North America", "Remote"),
    ("Remote", "Remote"),
])
def test_in_scope_or_unclear_rows_still_reach_the_agent(location, remote_text):
    _kept, ambiguous, discarded, _reasons = filter_stage.classify_postings(
        [_row(0, location, remote_text)], PROFILE, 0)
    assert [entry["identity_key"] for entry in ambiguous] == ["id:0"]
    assert discarded == []


def test_emea_regions_are_out_of_scope_only_for_profiles_outside_emea():
    criteria = PROFILE["criteria"]
    assert names_only_emea_regions_outside_scope("Home based - EMEA", "", criteria)
    assert not names_only_emea_regions_outside_scope("Remote - Global", "", criteria)
    assert not names_only_emea_regions_outside_scope("EMEA; Brazil", "", criteria)
    accepting = {**criteria, "location_scope": {**criteria["location_scope"], "eligibility_terms": ["emea"]}}
    assert not names_only_emea_regions_outside_scope("Home based - EMEA", "", accepting)
    european = {"location_scope": {"preferred": ["Brazil", "Portugal"]}}
    assert not names_only_emea_regions_outside_scope("Remote - Europe", "", european)
    regional = {"location_scope": {"preferred": ["Remote EMEA", "Brazil"]}}
    assert not names_only_emea_regions_outside_scope("Remote - Europe", "", regional)
    only_regions = {"location_scope": {"preferred": ["Remote LATAM"]}}
    assert not names_only_emea_regions_outside_scope("Remote - Europe", "", only_regions)
    city = {"location_scope": {"preferred": ["São Paulo"]}}
    assert not names_only_emea_regions_outside_scope("Remote - Europe", "", city)
    assert not names_only_emea_regions_outside_scope("Remote - Europe", "", None)


def test_an_unrestricted_preferred_region_keeps_emea_in_scope():
    # Codex review of #265: "Worldwide" next to a country holds EMEA too.
    for open_region in ("Worldwide", "Remote - Global", "Anywhere"):
        criteria = {"location_scope": {"preferred": ["Brazil", open_region]}}
        assert not names_only_emea_regions_outside_scope("Remote - EMEA", "Remote", criteria)


def test_a_remote_title_lets_the_body_hiring_scope_lift_a_location_limit():
    # Codex review of #265: the title's remote evidence reaches the scope gate as it reaches the evaluator.
    from ultron.core.models import ExtractedJob

    job = ExtractedJob(
        apply_url="https://boards.greenhouse.io/acme/jobs/1", domain="boards.greenhouse.io",
        title="Senior Backend Engineer (Remote, LATAM)", company="Acme", location="Canada", remote_text="Canada",
        body_text="Build PostgreSQL-backed APIs. This role can be based in Latin America.",
    )
    assert not filter_stage.outside_profile_scope(job, PROFILE["criteria"])
    assert filter_stage.outside_profile_scope(job.model_copy(update={"title": "Senior Backend Engineer"}),
                                              PROFILE["criteria"])



# A/B session sl1: a profile living in Germany queued rows in Paris, Amsterdam, Dublin or Stockholm that the heuristics
# left unsure; finalize drops such a row with or without an agent verdict, so it takes no agent slot either.
EU_PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "fixtures" / "benchmark" / "profiles" / "backend-engineer-spain-eu.yaml")
    .read_text(encoding="utf-8")
)
LEVEL_UNCLEAR_BODY = ("Fully remote role. Build PostgreSQL-backed APIs and distributed systems. 5+ years of experience. "
                      "You will mentor others. Applications open.")


def _eu_queue(title: str, location: str, remote_text: str) -> tuple[list[dict], list[dict]]:
    row = _row(0, location, remote_text)
    row["job"].update(title=title, body_text=LEVEL_UNCLEAR_BODY)
    _kept, ambiguous, discarded, _reasons = filter_stage.classify_postings([row], EU_PROFILE, 0)
    return ambiguous, discarded


@pytest.mark.parametrize(("location", "remote_text"), [
    ("Remote - Netherlands", "Remote - Netherlands"),
    ("Paris, France", "Remote"),
])
def test_european_scope_discards_unsure_rows_limited_to_another_country(location, remote_text):
    ambiguous, discarded = _eu_queue("Backend Engineer", location, remote_text)
    assert ambiguous == []
    assert [row["reason"] for row in discarded] == [filter_stage.SCOPE_DISCARD_REASON]


def test_european_scope_still_queues_unsure_rows_at_home():
    ambiguous, discarded = _eu_queue("Backend Engineer", "Remote - Spain", "Remote - Spain")
    assert [(entry["identity_key"], entry["heuristic"]["verdict"]) for entry in ambiguous] == [("id:0", "unsure")]
    assert discarded == []


def test_european_scope_keeps_the_review_of_a_heuristic_keep():
    # Without an agent, finalize shows such a keep as unsure (owner request of 2026-11-20).
    ambiguous, discarded = _eu_queue("Senior Backend Engineer", "Remote - Netherlands", "Remote - Netherlands")
    assert [(entry["identity_key"], entry["heuristic"]["verdict"]) for entry in ambiguous] == [("id:0", "keep")]
    assert discarded == []


# A/B session ab-bk2: remote rows that name only cities or applicant countries on other continents (Milan; Madrid,
# Warsaw, Gurugram, Kyiv with applicant country Ukraine) reached a LATAM profile's agent queue as heuristic keeps,
# because a remote job's city never limits it and the applicant locations were not read.
def _applicant_row(location: str, remote_text: str, applicants: str = "") -> dict:
    row = _row(0, location, remote_text)
    row["job"]["applicant_locations"] = applicants
    return row


@pytest.mark.parametrize(("location", "remote_text", "applicants"), [
    ("Milan; Madrid", "Remote", ""),
    ("Madrid", "Remote", ""),
    ("Warsaw", "Warsaw", ""),
    ("Gurugram", "Gurugram", ""),
    ("Kyiv", "Remote", "Ukraine"),
    ("Barcelona", "Remote", "Spain"),
    ("Istanbul; Izmir; Ankara", "Remote", "Turkey"),
])
def test_rows_naming_only_places_on_other_continents_skip_the_agent_queue(location, remote_text, applicants):
    _kept, ambiguous, discarded, _reasons = filter_stage.classify_postings(
        [_applicant_row(location, remote_text, applicants)], PROFILE, 0)
    assert ambiguous == []
    assert [row["reason"] for row in discarded] == [filter_stage.SCOPE_DISCARD_REASON]


@pytest.mark.parametrize(("location", "remote_text", "applicants"), [
    ("Global", "Remote", "USA"),  # a worldwide region wins over the applicant country
    ("LatAm", "Remote", "Panama"),
    ("Santo Domingo", "Remote", "Dominican Republic"),  # a Latin American country the profile does not name
    ("Lima", "Remote", "Peru"),
    ("Egypt; Brazil; Nigeria", "Remote", "Brazil | Nigeria | Egypt"),
    ("Romania; Brazil; Sweden", "Remote", ""),
    ("Kyiv", "Remote", ""),  # an unknown city alone says nothing
    ("Milan; Valencia", "Remote", ""),  # Valencia is also a Venezuelan city
    ("Home Based - Americas; Home based - EMEA", "Remote", ""),
    ("Bengaluru", "Remote", "Worldwide"),
])
def test_rows_naming_an_in_scope_or_unknown_place_still_reach_the_agent(location, remote_text, applicants):
    _kept, ambiguous, discarded, _reasons = filter_stage.classify_postings(
        [_applicant_row(location, remote_text, applicants)], PROFILE, 0)
    assert [entry["identity_key"] for entry in ambiguous] == ["id:0"]
    assert discarded == []


def test_a_body_opening_the_role_to_the_scope_keeps_an_other_continent_city():
    row = _applicant_row("Madrid", "Remote")
    row["job"]["body_text"] += " This position is open to candidates based in Latin America."
    _kept, ambiguous, _discarded, _reasons = filter_stage.classify_postings([row], PROFILE, 0)
    assert [entry["identity_key"] for entry in ambiguous] == ["id:0"]
