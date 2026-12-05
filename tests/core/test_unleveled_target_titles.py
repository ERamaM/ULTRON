"""A title holding a target title that names no level passes a required seniority check."""

from __future__ import annotations

import pytest

from ultron.core.rules.role_matching import is_senior_title

LEVELS = ["senior", "manager", "controller", "lead", "head", "principal"]
TARGETS = ["Senior FP&A Analyst", "Finance Business Partner", "FP&A Manager"]


# Live (campaign E08): PVcase's "Finance Business Partner" roles, a target title of the profile, were discarded as
# seniority_not_senior because the title names no level word.
@pytest.mark.parametrize(("title", "expected"), [
    ("Finance Business Partner (Revenue & Product)", True),
    ("Finance Business Partner", True),
    ("Junior Finance Business Partner", False),  # an excluded level still fails
    ("FP&A Analyst", False),  # the target "Senior FP&A Analyst" names a level, so it exempts nothing
    ("Senior FP&A Analyst", True),
])
def test_unleveled_target_titles(title, expected):
    assert is_senior_title(title, ["fp&a"], level_terms=LEVELS, excluded_level_terms=["junior", "intern"],
                           target_titles=TARGETS) is expected


def test_without_target_titles_the_level_is_still_required():
    assert not is_senior_title("Finance Business Partner", ["fp&a"], level_terms=LEVELS)


# Codex review: a posting that names a level of its own keeps the configured level check.
@pytest.mark.parametrize(("title", "expected"), [
    ("ML Engineer", True),
    ("Mid ML Engineer", True),
    ("Senior ML Engineer", False),
    ("ML Engineer II", False),
    ("Staff Nurse", True),  # "staff" belongs to the target title here, not a level of the posting
])
def test_a_title_naming_another_level_is_not_exempted(title, expected):
    assert is_senior_title(title, ["ml engineer", "nurse"], level_terms=["mid"],
                           target_titles=["ML Engineer", "Staff Nurse"]) is expected
