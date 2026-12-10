"""State and province codes and cities named after a locality resolve to their country (A/B session rn1).

A Workday board of an employer with clinics in two countries listed "Buderim, Sunshine Coast, QLD", "St Leonards,
Sydney" and "Joondalup, , WA" for a profile in England: none was read as limited, so all went to the agent.
"""

from __future__ import annotations

import pytest

from ultron.core.models import ExtractedJob
from ultron.core.rules.geography import listed_countries, other_country_restriction
from ultron.stages import filter as filter_stage

ENGLAND = {"location_scope": {"preferred": ["London", "England"], "eligibility_terms": ["united kingdom", "uk"]}}
AUSTRALIA = {"location_scope": {"preferred": ["Australia"]}}
USA = {"location_scope": {"preferred": ["United States"]}}
CANADA = {"location_scope": {"preferred": ["Canada"]}}
MEXICO = {"location_scope": {"preferred": ["Mexico"]}}
ITALY = {"location_scope": {"preferred": ["Italy"]}}
IRELAND = {"location_scope": {"preferred": ["Ireland"]}}


@pytest.mark.parametrize(("location", "expected"), [
    ("Buderim, Sunshine Coast, QLD", "australia"),
    ("Frankston, VIC", "australia"),
    ("Sydney, NSW 2000", "australia"),
    ("St Leonards, Sydney, NSW", "australia"),
    ("St Leonards, Sydney", None),  # Sydney is in Nova Scotia too: no country without other evidence
    ("Southport, Gold Coast", "australia"),
    ("Toronto, ON", "canada"),
    ("Ottawa, ON", "canada"),
    ("Calgary, AB", None),  # "AB" is also a Spanish province and a Swedish county
    ("Greenfields, WA; Perth, QLD", "australia"),  # "WA" read through the other Australian code
    ("Joondalup, , WA", "united states"),  # either reading of "WA" is outside the profile's homes
    ("WA-Murdoch-Fiona Stanley Hospital", "united states"),
    ("Seattle, WA", "united states"),
    ("Washington", None),  # a town in England as well: no code, no limit
    ("St Austell, Saint Austell, United Kingdom", None),
    ("Cairns, North", None),  # the city before a direction word is left to the agent
])
def test_codes_and_cities_after_a_locality_name_their_country(location, expected):
    assert other_country_restriction(location, "", ENGLAND, "", remote_job=False) == expected


@pytest.mark.parametrize(("location", "criteria"), [
    ("Joondalup, , WA", AUSTRALIA),
    ("Brisbane, QLD", AUSTRALIA),
    ("WA-Murdoch-Fiona Stanley Hospital", AUSTRALIA),
    ("Seattle, WA", USA),
    ("Toronto, ON", CANADA),
    ("Darwin, NT", CANADA),  # "NT" is also a Canadian territory
    ("Tijuana, BC", MEXICO),  # "BC" is also Baja California
    ("Monza, MB", ITALY),  # "MB" is also Monza and Brianza
    ("Dublin, Milan", IRELAND),  # a comma list of cities names a home city too
])
def test_a_code_with_a_home_reading_never_limits(location, criteria):
    assert other_country_restriction(location, "", criteria, "", remote_job=False) is None


def test_a_leading_work_mode_word_is_no_province_code():
    assert other_country_restriction("ON-SITE", "", ENGLAND, "", remote_job=False) is None
    assert other_country_restriction("ON-Toronto", "", ENGLAND, "", remote_job=False) is None
    assert other_country_restriction("Dublin, Milan", "On-site", ENGLAND, "", remote_job=False) == "ireland"


def test_unambiguous_codes_count_as_listed_countries():
    assert listed_countries("Buderim, Sunshine Coast, QLD") == {"australia"}
    assert listed_countries("Toronto, ON; Ottawa, ON") == {"canada"}
    assert listed_countries("Joondalup, , WA") == frozenset()  # two readings: no single country


def test_the_filter_drops_such_postings_before_the_agent():
    job = ExtractedJob(title="Registered Nurse", company="Clinic Group", location="Buderim, Sunshine Coast, QLD",
                       remote_text="", body_text="Join our oncology nursing team.", apply_url="https://example.com/1",
                       domain="example.com")
    assert filter_stage.outside_profile_scope(job, ENGLAND) is True
    assert filter_stage.outside_profile_scope(job.model_copy(update={"location": "Guildford"}), ENGLAND) is False


def test_a_code_naming_a_home_is_not_overridden_by_a_foreign_city():
    # Codex review of #267: "Seattle, WA" may be home for a US profile, so Brisbane alone must not limit the list.
    assert other_country_restriction("Brisbane; Seattle, WA", "", USA, "", remote_job=False) is None
    assert other_country_restriction("Brisbane; Joondalup, WA", "", AUSTRALIA, "", remote_job=False) is None
    assert other_country_restriction("Brisbane", "", USA, "", remote_job=False) == "australia"


def test_a_bare_sydney_is_not_limited_for_a_canadian_profile():
    # Codex review of #267: Sydney, Nova Scotia exists.
    assert other_country_restriction("Sydney", "", CANADA, "", remote_job=False) is None
