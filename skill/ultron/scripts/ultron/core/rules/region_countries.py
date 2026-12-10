"""The countries of a profile's location scope, for keeping in-scope places when a long place list is summarized."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from ultron.core.rules.geo_eu import EEA_NON_EU_COUNTRY_TERMS, EU_COUNTRY_TERMS
from ultron.core.rules.geography import (
    COUNTRY_ALIASES,
    COUNTRY_TERMS,
    GENERIC_REGION_TOKENS,
    WIDE_REGION_PHRASES,
    WIDE_REGION_WORDS,
    location_scope,
    names_home_place,
    names_wide_region,
)
from ultron.core.rules.term_matching import find_terms, normalize_text

# Wide regions whose countries are listed below. A scope naming any other region (LATAM, APAC, Americas) has no
# known country set.
EUROPEAN_REGIONS = frozenset({
    "europe", "european", "europa", "eu", "ue", "eea", "schengen", "nordics", "dach", "benelux",
    "european union", "european economic area",
})
# Regions that hold every country: they add no country to keep.
OPEN_REGIONS = frozenset({"worldwide", "anywhere", "global", "international", "mundo", "any country", "cualquier pais"})
_EUROPE_BEYOND_EEA = (
    "united kingdom", "switzerland", "ukraine", "serbia", "albania", "moldova", "belarus", "bosnia and herzegovina",
    "north macedonia", "montenegro", "kosovo",
)
# EMEA adds the Middle East and Africa to Europe; these are the countries of that part the rules already name.
_MIDDLE_EAST_AND_AFRICA = (
    "israel", "turkey", "united arab emirates", "saudi arabia", "qatar", "kuwait", "oman", "bahrain", "egypt",
    "morocco", "tunisia", "algeria", "south africa", "nigeria", "kenya",
)


def country_spellings(place: str) -> tuple[str, ...]:
    """Every spelling of ``place`` in ``COUNTRY_ALIASES`` ("germany" -> "germany", "deutschland"), else ``(place,)``."""
    return next((group for group in COUNTRY_ALIASES if place in group), (place,))


def _with_spellings(countries: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(spelling for country in countries for spelling in country_spellings(country)))


EUROPEAN_COUNTRIES = _with_spellings(sorted({*EU_COUNTRY_TERMS, *EEA_NON_EU_COUNTRY_TERMS, *_EUROPE_BEYOND_EEA}))
EMEA_COUNTRIES = (*EUROPEAN_COUNTRIES, *_with_spellings(_MIDDLE_EAST_AND_AFRICA))


def _region_countries(text: str) -> tuple[str, ...] | None:
    regions = {*find_terms(text, WIDE_REGION_WORDS), *find_terms(text, WIDE_REGION_PHRASES)}
    countries: list[str] = []
    for region in regions:
        if region == "emea":
            countries.extend(EMEA_COUNTRIES)
        elif region in EUROPEAN_REGIONS:
            countries.extend(EUROPEAN_COUNTRIES)
        elif region not in OPEN_REGIONS:
            return None
    return tuple(countries)


def scope_place_terms(scope_terms: Iterable[str]) -> tuple[str, ...] | None:
    """The places a listed place must name to lie in the scope, or ``None`` when the scope's countries are unknown.

    A country or city counts with its other spellings ("Germany" also matches "Deutschland"); a European region
    ("Remote EU") counts as the European countries and EMEA adds the Middle East and Africa; a worldwide region adds
    nothing; any other region ("Remote LATAM") gives ``None``.
    """
    terms: list[str] = []
    for raw in scope_terms:
        text = " ".join(w for w in re.findall(r"\w+", normalize_text(raw)) if w not in GENERIC_REGION_TOKENS)
        if not text:
            continue
        countries = _region_countries(text) if names_wide_region(text) else country_spellings(text)
        if countries is None:
            return None
        terms.extend(countries)
    return tuple(dict.fromkeys(terms))


# Regions a long place list may cover, widest first, each with its country groups (a country with its spellings).
_COVERABLE_REGIONS = tuple(
    (label, tuple(dict.fromkeys(country_spellings(country) for country in countries)))
    for label, countries in (("EMEA", EMEA_COUNTRIES), ("Europe", EUROPEAN_COUNTRIES), ("the EU", EU_COUNTRY_TERMS))
)
# Share of a region's country groups a list must name to cover it: a spelling the rules keep apart from its country
# ("espana" beside "spain") must not hide that a 150-place list covers Europe.
_COVERAGE_SHARE = 0.9


def widest_covered_region(places: Iterable[str]) -> str:
    """The widest region of EMEA, Europe and the EU whose countries ``places`` mostly names (``""`` for none).

    "Mostly" is ``_COVERAGE_SHARE`` of its countries: a covered region may still miss one of them.
    """
    named = {" ".join(normalize_text(place).split()) for place in places}
    for label, groups in _COVERABLE_REGIONS:
        covered = sum(1 for group in groups if named.intersection(group))
        if covered >= _COVERAGE_SHARE * len(groups):
            return label
    return ""


def _scope_lies_outside_emea(preferred: Iterable[str]) -> bool:
    """Whether every ``location_scope.preferred`` entry is a known country outside EMEA or a region that is neither
    European nor EMEA ("Brazil", "Remote LATAM"), with at least one country among them. An unrestricted entry
    ("Worldwide", "Remote - Global") holds EMEA too."""
    countries = 0
    for entry in preferred:
        if find_terms(normalize_text(entry), OPEN_REGIONS):
            return False
        text = " ".join(w for w in re.findall(r"\w+", normalize_text(entry)) if w not in GENERIC_REGION_TOKENS)
        if not text:
            continue
        if names_wide_region(text):
            if {*find_terms(text, WIDE_REGION_WORDS), *find_terms(text, WIDE_REGION_PHRASES)} & _EMEA_REGIONS:
                return False
            continue
        if text not in COUNTRY_TERMS and not any(text in group for group in COUNTRY_ALIASES):
            return False
        if text in EMEA_COUNTRIES:
            return False
        countries += 1
    return countries > 0


_EMEA_REGIONS = frozenset({*EUROPEAN_REGIONS, "emea"})
# Region words that name no place on their own ("Remote - Global"): they neither open nor limit a field here.
_OPEN_REGION_WORDS = frozenset({*OPEN_REGIONS, *GENERIC_REGION_TOKENS})


def names_only_emea_regions_outside_scope(location: str, remote_text: str, criteria: Mapping[str, Any] | None) -> bool:
    """Whether the location fields name only European or EMEA regions ("Home based - EMEA", "Remote - Europe") for a
    profile whose preferred places all lie outside EMEA ("Brazil", "Remote LATAM") and whose eligibility terms name
    none of those regions.

    Session ab-bk1: a Latin American profile sent "Home based - EMEA" postings to the agent, which dropped them all.
    A field that also names a country, a home place or a region outside EMEA ("Americas; EMEA") is not read this way.
    """
    scope = location_scope({"criteria": criteria or {}})
    if not _scope_lies_outside_emea(scope["preferred"]):
        return False
    text = normalize_text(f"{location or ''}\n{remote_text or ''}")
    if find_terms(text, COUNTRY_TERMS) or names_home_place(location, remote_text, criteria):
        return False
    regions = {*find_terms(text, WIDE_REGION_WORDS), *find_terms(text, WIDE_REGION_PHRASES)} - _OPEN_REGION_WORDS
    accepted = {normalize_text(term) for term in scope["eligibility_terms"]}
    return bool(regions) and regions <= _EMEA_REGIONS and not regions & accepted
