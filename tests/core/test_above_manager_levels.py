"""A profile that targets management levels reads director, VP and head titles as senior."""

from __future__ import annotations

import pytest

from ultron.core.rules.role_matching import is_senior_title

FOCUS = ("finance manager", "financial controller", "head of finance", "accounting manager")
MANAGEMENT_LEVELS = ("senior", "manager", "controller", "lead", "head", "principal")
EXCLUDED = ("intern", "junior", "entry", "graduate", "clerk", "assistant")


@pytest.mark.parametrize("title", [
    "Commercial Finance Director, EMEA", "VP Finance", "Vice President, FP&A", "Associate Director Commercial Finance",
])
def test_levels_above_manager_are_senior_for_a_management_profile(title):
    assert is_senior_title(title, FOCUS, level_terms=MANAGEMENT_LEVELS, excluded_level_terms=EXCLUDED)


def test_excluded_levels_still_fail_above_manager():
    assert not is_senior_title("Assistant Director Finance", FOCUS, level_terms=MANAGEMENT_LEVELS,
                               excluded_level_terms=EXCLUDED)


def test_an_engineer_profile_still_reads_a_director_as_another_job():
    levels = ("senior", "lead", "staff")
    assert not is_senior_title("Director of Engineering", ("ml engineer",), level_terms=levels)
    assert not is_senior_title("Engineering Director", ("ml engineer",))
