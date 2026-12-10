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
