"""On-site and hybrid rows in a foreign city are limited to that city's country (campaign E15)."""

from __future__ import annotations

import pytest

from ultron.core.rules.geography import other_country_restriction

CRITERIA = {"location_scope": {"preferred": ["Madrid", "Spain"]}}


@pytest.mark.parametrize(("location", "remote_text", "country"), [
    ("Stockholm HQ", "On-site", "sweden"),
    ("Malmö", "On-site", "sweden"),
    ("PL-Warsaw-Lixa C", "On-site", "poland"),
    ("Sofia", "Hybrid", "bulgaria"),
    ("Krakow", "Hybrid Work: A flexible arrangement combining remote work with our office", "poland"),
    ("Baku", "On-site", "azerbaijan"),
    ("CASABLANCA", "Hybrid CASABLANCA", "morocco"),
    ("Taiwan", "In-office expectations", "taiwan"),
    ("Kuwait City, Kuwait", "On-site", "kuwait"),  # campaign C15
    ("Berlin", "Remote", None),  # a remote posting may hire across a region
    ("Madrid HQ", "On-site", None),  # a home place
    ("London, Ontario", "On-site", None),  # a region the table cannot vouch for
])
def test_foreign_city_limits(location, remote_text, country):
    assert other_country_restriction(location, remote_text, CRITERIA, "", remote_job=False) == country
