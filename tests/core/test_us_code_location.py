"""An upper-case "US" in a posting's location fields limits it to the United States."""

from __future__ import annotations

import pytest

from ultron.core.rules.geography import other_country_restriction

EU_HOME = {"location_scope": {"preferred": ["Spain", "Remote EU"]}}


# Live (campaign E08, unattended): "US - Remote" and "Remote, US" FP&A roles were kept for a Remote-EU profile.
@pytest.mark.parametrize(("location", "remote"), [("US - Remote", "Remote"), ("Remote, US", "remote"),
                                                  ("Remote (US)", "")])
def test_us_code_in_location_fields_is_the_united_states(location, remote):
    assert other_country_restriction(location, remote, EU_HOME, "") == "united states"


@pytest.mark.parametrize(("location", "remote", "criteria"), [
    ("US - Remote", "Remote", {"location_scope": {"preferred": ["United States"]}}),  # a home
    ("Remote", "Join us from anywhere in the EU", EU_HOME),  # the pronoun, in lower case
    ("Remote US or EU", "Remote", EU_HOME),  # also names a region the profile takes
])
def test_us_code_is_not_flagged_for_a_home_the_pronoun_or_a_wider_region(location, remote, criteria):
    assert other_country_restriction(location, remote, criteria, "") is None
