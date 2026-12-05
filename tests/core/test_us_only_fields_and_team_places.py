"""US-only location fields and the places a team already works do not make a posting European."""

from __future__ import annotations

import pytest

from ultron.core.rules.geo_eu import classify_eu_eligibility, classify_eu_remote_policy
from ultron.core.rules.geography import assess_geography, fields_limited_outside_europe

PORTUGAL = ("Portugal", "Lisbon", "Remote EU")


# Live (campaign E12): Medium's "Remote - US" role, whose body says "we're fully remote and have teammates
# across the U.S. & France", was a remote_eu / high-eligibility heuristic keep for a Portugal profile.
def test_where_teammates_work_is_not_eligibility():
    text = "we're fully remote and have teammates across the u.s. & france"
    assert classify_eu_remote_policy(text) is None and classify_eu_eligibility(text) is None
    assert classify_eu_eligibility("remote role open to candidates in france") == "high"


# Live (campaign E12): "US - Remote" (Hims & Hers) and "Remote - North America" (Alpaca) were heuristic keeps.
@pytest.mark.parametrize(("location", "remote"), [("US - Remote", "Remote"),
                                                  ("Remote - North America", "Remote - North America")])
def test_us_or_north_america_fields_conflict_with_a_european_profile(location, remote):
    assert fields_limited_outside_europe(location, remote)
    assert assess_geography(location=location, remote_text=remote, body_text="Design great products.",
                            target_regions=PORTUGAL).conflict


@pytest.mark.parametrize(("location", "remote"), [("Remote US or EU", "Remote"), ("US, Spain", "Remote"),
                                                  ("Remote", "Join us from anywhere"), ("Remote", "Remote")])
def test_fields_that_name_europe_or_only_the_pronoun_are_not_limited(location, remote):
    assert not fields_limited_outside_europe(location, remote)


def test_a_european_body_signal_still_wins_over_us_fields():
    body = "This is a remote role open to candidates in France, Spain and Portugal."
    assert not assess_geography(location="US - Remote", remote_text="Remote", body_text=body,
                                target_regions=PORTUGAL).conflict


# Codex review (PR #170): a European city next to the US code is a mixed list, not a US-only one.
@pytest.mark.parametrize("location", ["Berlin | US", "Amsterdam | US", "London, US", "Vigo / US"])
def test_a_european_city_in_the_fields_is_not_us_only(location):
    assert not fields_limited_outside_europe(location, "Remote")


@pytest.mark.parametrize("location", ["Berlin | US", "Amsterdam | US", "Vigo / US"])
def test_an_eu_city_next_to_the_us_code_does_not_conflict(location):
    assert not assess_geography(location=location, remote_text="Remote", body_text="",
                                target_regions=("Germany", "Berlin")).conflict


# Codex review (PR #170, round 2): a body naming a worldwide scope where people work wins over US fields, as in
# other_country_restriction.
def test_a_worldwide_body_scope_wins_over_us_fields():
    assert not fields_limited_outside_europe("US - Remote", "Remote", "This role is remote worldwide.")
    assert not assess_geography(location="US - Remote", remote_text="Remote", body_text="This role is remote worldwide.",
                                target_regions=("Germany", "Berlin", "Remote EU")).conflict
    assert fields_limited_outside_europe("US - Remote", "Remote", "Our global platform serves millions.")


# Codex review (PR #170, round 3): a recruiting statement about team members is a hiring location, not staff.
def test_recruiting_team_members_in_a_country_is_still_eligibility():
    for body in ("We are recruiting remote team members in Germany.", "We are looking for remote employees in France."):
        assert not assess_geography(location="US - Remote", remote_text="Remote", body_text=body,
                                    target_regions=("Germany", "Berlin", "Remote EU")).conflict
    assert classify_eu_eligibility("our employees in france and the u.s. enjoy remote work") is None
