"""Location fields that name one other country limit a posting, however they spell it (A/B session fs2)."""

from __future__ import annotations

import pytest

from ultron.core.rules.geography import listed_countries, other_country_restriction

CRITERIA = {"location_scope": {"preferred": ["Madrid", "Spain", "Remote EU"]}}


@pytest.mark.parametrize(("location", "remote_text", "remote_job", "country"), [
    # Session fs2: "Anywhere in France" read as an open region, so a hybrid role there stayed a confident keep.
    ("Anywhere in France", "Hybrid", False, "france"),
    ("Anywhere in the Netherlands", "Remote", True, "netherlands"),
    ("Anywhere in France, Belgium, Spain", "Hybrid", False, None),  # names a home country
    ("Anywhere in Europe", "Remote", True, None),  # a region
    ("Remote - Anywhere in the world", "Remote", True, None),
    ("Anywhere", "Remote", True, None),
    # Session fs2: Minsk was missing from the major-city table.
    ("Minsk", "Minsk", False, "belarus"),
])
def test_location_fields_naming_one_other_country_limit_the_posting(location, remote_text, remote_job, country):
    assert other_country_restriction(location, remote_text, CRITERIA, "", remote_job=remote_job,
                                     body_lifts=False) == country


@pytest.mark.parametrize(("fields", "expected"), [
    # Session fs2: a Lever board tags its remote postings "#RemoteGermany", which named no country.
    ("Remote | #RemoteGermany | remote | remote", {"germany"}),
    ("#RemoteNetherlands", {"netherlands"}),
    ("#LI-Remote", set()),
])
def test_tagged_places_name_their_country(fields, expected):
    assert listed_countries(fields) == expected
