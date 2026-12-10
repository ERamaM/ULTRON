"""Locations naming a city with "City" or an upper-case country code resolve to their country (session ab-mat1)."""

from __future__ import annotations

CRITERIA = {"location_scope": {"preferred": ["Portugal", "Europe"]}}


def test_upper_case_country_codes_ending_a_location_entry_name_their_country():
    from ultron.core.rules.city_countries import coded_countries
    from ultron.core.rules.geography import other_country_restriction

    assert other_country_restriction("Mohali, IND", "", CRITERIA, remote_job=False) == "india"
    assert other_country_restriction("Porto, PRT", "", CRITERIA, remote_job=False) is None  # a home country
    assert coded_countries("Mohali, IND") == ["india"]
    assert coded_countries("Lyon, FRA; Hsinchu, TWN | Remote") == ["france", "taiwan"]
    assert coded_countries("Mohali, ind") == coded_countries("IND") == coded_countries("Toronto, CAN") == []


def test_a_city_named_with_city_resolves_and_city_names_of_their_own_stay():
    from ultron.core.rules.geography import listed_countries, other_country_restriction

    assert other_country_restriction("Taipei City", "", CRITERIA, remote_job=False) == "taiwan"
    assert "india" in listed_countries("Mohali, IND")
    assert listed_countries("Mexico City") == {"mexico"}
    assert listed_countries("Springfield City") == frozenset()


def test_a_home_city_listed_beside_a_coded_country_lifts_the_limit():
    from ultron.core.rules.geography import other_country_restriction

    assert other_country_restriction("Mohali, IND; Porto", "", CRITERIA, remote_job=False) is None
    assert other_country_restriction("Mohali, IND", "", CRITERIA, remote_job=False) == "india"
