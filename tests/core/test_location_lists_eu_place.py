"""A location list naming an EU place is not a non-EU remote conflict (issue #156)."""

from __future__ import annotations

import pytest

from ultron.core.rules.geography import assess_geography, location_lists_an_eu_place

TARGETS = ("Madrid", "Spain", "Remote Spain")


@pytest.mark.parametrize(("location", "expected"), [
    ("Milan; London; Madrid", True),
    ("London | Berlin", True),
    ("London; New York", False),
    # Codex review of #175: a city with a non-EU region is not an EU place.
    ("Paris, TX; Austin, TX", False),
    ("Berlin, CT; Boston, MA", False),
    ("London; Lyon, France", True),
    # Campaign C21: Cohere's "Europe; Canada; New York" names Europe as a region.
    ("Europe; Canada; New York", True),
    ("EMEA | US", True),
    ("Remote - Europe; Remote - Canada", True),
    ("Canada; New York", False),
    ("Europe", False),  # one place: not a list
    ("Madrid", False),  # one place: not a list
    ("", False),
])
def test_location_lists_an_eu_place(location, expected):
    assert location_lists_an_eu_place(location) is expected


# Live (campaign E15): Prima's "Milan; London; Madrid" remote role was discarded as non-EU remote.
def test_multi_city_list_with_an_eu_city_is_no_conflict():
    assert not assess_geography(location="Milan; London; Madrid", remote_text="Remote", body_text="",
                                target_regions=TARGETS).conflict
    assert assess_geography(location="London; New York", remote_text="Remote", body_text="",
                            target_regions=TARGETS).conflict
