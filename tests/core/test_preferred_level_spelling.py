"""A preferred level term matches its hyphen and space spellings in a title (A/B session sl1)."""

from __future__ import annotations

import pytest

from ultron.core.rules.role_matching import is_senior_title
from ultron.core.rules.seniority_levels import names_below_senior_level

# Session sl1: a profile preferring "mid-market" had "Mid Market Account Executive" discarded as not senior.
PREFERRED = ("senior", "sr.", "mid-market", "enterprise", "key account")


@pytest.mark.parametrize("title", [
    "Mid Market Account Executive (m/w/d) - Germany",
    "Mid-Market Account Executive",
    "Key-Account Manager DACH",
])
def test_preferred_term_matches_hyphen_and_space_spellings(title):
    assert is_senior_title(title, ["account executive", "account manager"], level_terms=PREFERRED,
                           excluded_level_terms=["junior"])


def test_space_spelled_preference_matches_a_hyphenated_title():
    assert is_senior_title("Mid-Market Account Executive", ["account executive"], level_terms=("mid market",))


def test_unrelated_title_still_names_no_level():
    assert not is_senior_title("Market Analyst", ["market analyst"], level_terms=PREFERRED)


def test_preferred_spelling_variant_is_not_below_senior():
    assert not names_below_senior_level("Mid Level Engineer", ("senior", "mid-level"))
    assert names_below_senior_level("Mid-level Engineer", ("senior", "staff"))


def test_a_hyphenated_preferred_level_is_not_below_senior_in_its_spaced_spelling():
    assert not names_below_senior_level("Semi Senior Backend Engineer", ("senior", "semi-senior"))
