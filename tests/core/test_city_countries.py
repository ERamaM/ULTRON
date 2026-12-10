"""A location naming only a major foreign city ("Milan") is limited to that city's country."""

from __future__ import annotations

import pytest

from ultron.core.rules.city_countries import CITY_COUNTRIES
from ultron.core.rules.geography import other_country_restriction
from ultron.core.rules.term_matching import normalize_text

HOME = {"location_scope": {"preferred": ["Spain", "Madrid", "Remote EU"]}}


# Live (campaign E06): seven Milan-only roles survived finalize as unsure for a profile based in Spain.
@pytest.mark.parametrize(("location", "expected"), [
    ("Milan", "italy"),
    ("Lisbon", "portugal"),
    ("London", "united kingdom"),
    ("Doha", "qatar"),
    ("Milan; Madrid", None),  # also names a home place
    ("Madrid", None),
    ("Remote", None),
])
def test_city_only_locations_name_their_country(location, expected):
    assert other_country_restriction(location, "", HOME, "", remote_job=False) == expected


def test_a_remote_posting_in_a_foreign_city_is_not_limited():
    assert other_country_restriction("Milan", "Remote", HOME, "", remote_job=False) is None
    # Codex review: remote work stated only in the body, known to the caller, leaves the city alone too.
    assert other_country_restriction("Milan", "", HOME, "This is a fully remote role.", remote_job=True) is None


def test_a_list_naming_a_city_in_a_home_country_is_not_limited():
    # Codex review: "Milan; Dublin" for a profile in Ireland lists an eligible city.
    ireland = {"location_scope": {"preferred": ["Ireland"]}}
    assert other_country_restriction("Milan; Dublin", "On-site", ireland, "", remote_job=False) is None
    assert other_country_restriction("Milan; Paris", "On-site", ireland, "", remote_job=False) == "italy"


def test_a_city_in_a_home_country_is_not_limited():
    assert other_country_restriction("Milano", "", {"location_scope": {"preferred": ["Italy"]}}, "") is None


def test_city_table_keys_and_values_are_folded():
    for city, country in CITY_COUNTRIES.items():
        assert normalize_text(city) == city and normalize_text(country) == country


@pytest.mark.parametrize("location", ["Paris, TX", "Berlin, New Hampshire"])
def test_a_us_place_named_after_a_foreign_city_is_domestic_for_a_us_profile(location):
    # Codex review: US state evidence wins over the city table.
    us_home = {"location_scope": {"preferred": ["United States"]}}
    assert other_country_restriction(location, "On-site", us_home, "", remote_job=False) is None
    assert other_country_restriction(location, "On-site", HOME, "", remote_job=False) == "united states"


@pytest.mark.parametrize("location", ["London, Ontario", "London, ON", "London (Ontario)", "London (ON)"])
def test_a_city_with_a_region_the_table_cannot_vouch_for_is_left_alone(location):
    # Codex review: "London, Ontario" is domestic for a profile in Canada; only a bare city name is mapped. A region in
    # brackets is a qualifier too, not a note to drop (Codex review, round 3).
    canada = {"location_scope": {"preferred": ["Canada"]}}
    assert other_country_restriction(location, "On-site", canada, "", remote_job=False) is None


# A/B session ab-sc2: "Chennai, Tamil Nadu" and "Chennai (ex Madras)" reached a Mexico profile's rescue slots,
# because a city followed by its state or a note was never read as that city.
@pytest.mark.parametrize("location", ["Chennai, Tamil Nadu", "Chennai (ex Madras)", "Chennai (formerly Madras)",
                                      "Pune, Maharashtra, India"])
def test_a_city_with_its_own_state_or_a_note_names_its_country(location):
    mexico = {"location_scope": {"preferred": ["Mexico"]}}
    assert other_country_restriction(location, "On-site", mexico, "", remote_job=False) == "india"


def test_a_state_of_another_country_than_the_city_is_left_alone():
    canada = {"location_scope": {"preferred": ["Canada"]}}
    assert other_country_restriction("London, Tamil Nadu", "On-site", canada, "", remote_job=False) is None
