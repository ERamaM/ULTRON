"""Home-based location fields name a remote region ("Home based - EMEA"), like "Remote - EMEA"."""

from __future__ import annotations

import pytest

from ultron.core.rules.geo_eu import classify_eu_remote_policy
from ultron.core.rules.geography import assess_geography

EU_PROFILE_REGIONS = ["Spain", "Remote EU", "Remote Europe", "Remote EMEA"]


@pytest.mark.parametrize(("text", "policy"), [
    ("Home based - EMEA", "remote_emea"),
    ("Home-based - EMEA", "remote_emea"),
    ("Home based - Europe", "remote_europe"),
    ("Home Based - Americas", None),
])
def test_home_based_regions_are_remote_policies(text, policy):
    assert classify_eu_remote_policy(text) == policy


def test_a_role_home_based_in_emea_or_the_americas_is_open_to_a_european_profile():
    # Live miss (Canonical FP&A Manager): discarded as non_eu_remote because the London office and AMER flagged
    # the location and "Home based - EMEA" was not read as a positive region.
    geography = assess_geography(
        location="Home Based - Americas; Home based - EMEA; Office Based - London, UK",
        remote_text="This is a remote role, in AMER or EMEA time zones. | #LI-remote",
        body_text="", target_regions=EU_PROFILE_REGIONS,
    )
    assert geography.conflict is False and geography.remote_policy == "remote_emea"


def test_a_role_home_based_only_in_the_americas_still_conflicts():
    geography = assess_geography(location="Home Based - Americas; Office Based - Boston, MA", remote_text="",
                                 body_text="", target_regions=EU_PROFILE_REGIONS)
    assert geography.remote_policy is None
