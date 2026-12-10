"""The countries of a profile's location scope used to summarize long place lists."""

from __future__ import annotations

from ultron.core.rules.region_countries import EMEA_COUNTRIES, EUROPEAN_COUNTRIES, scope_place_terms


def test_european_regions_resolve_to_european_countries():
    terms = scope_place_terms(("Remote EU", "within europe"))
    assert terms is not None
    assert {"germany", "deutschland", "united kingdom", "norway"} <= set(terms)
    assert "costa rica" not in terms


def test_emea_adds_the_middle_east_and_africa():
    assert set(scope_place_terms(("Remote EMEA",)) or ()) == set(EMEA_COUNTRIES)
    assert "united arab emirates" in EMEA_COUNTRIES and "united arab emirates" not in EUROPEAN_COUNTRIES


def test_countries_keep_their_spellings_and_open_regions_add_nothing():
    assert scope_place_terms(("Germany", "Remote Worldwide", "Remote", "")) == ("germany", "deutschland")
    assert scope_place_terms(("Dublin",)) == ("dublin",)


def test_unknown_regions_give_none():
    assert scope_place_terms(("Remote LATAM",)) is None
    assert scope_place_terms(("Spain", "APAC")) is None
