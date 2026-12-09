"""A role-family discard reaches the agent only when its title names the profile's own role family."""

from __future__ import annotations

import pytest

from ultron.core.decision.ambiguity import RoleTitleSignal

FINANCE = {
    "role_focus_terms": ["finance manager", "financial controller", "fp&a manager", "senior fp&a analyst",
                         "head of finance", "accounting manager", "finance business partner",
                         "revenue operations finance"],
    "target_titles": ["Finance Manager", "Financial Controller", "Senior FP&A Analyst", "FP&A Manager",
                      "Accounting Manager", "Senior Financial Analyst", "Finance Business Partner"],
    "role_signal_terms": ["fp&a", "budgeting", "forecasting", "consolidation", "netsuite"],
    "seniority": {"required": True, "preferred_terms": ["senior", "manager", "controller", "lead", "head"]},
}
ML = {
    "role_focus_terms": ["ai engineer", "machine learning engineer", "ml engineer", "applied scientist"],
    "target_titles": ["Senior Machine Learning Engineer", "Senior ML Engineer", "Senior AI Engineer"],
    "role_signal_terms": ["machine learning", "deep learning", "applied ai"],
}


# Three live finance runs sent about 20 rows like these to the agent, which discarded them all.
@pytest.mark.parametrize("title", [
    "Business Operations Manager", "Senior Business Audit Manager", "Affiliate Business Development Manager - MENA",
    "Operations Analyst", "Treasury Operations Analyst", "Lead Product Manager - Business Lines",
    "Revenue Operations Manager",
])
def test_finance_profile_rejects_titles_without_its_family(title):
    assert not RoleTitleSignal.from_criteria(FINANCE).matches(title)


@pytest.mark.parametrize("title", [
    "Financial Risk Manager", "Finance Director", "Group FP&A Lead", "Consolidation Manager",
    "Senior Commercial Finance Business Partner",
])
def test_finance_profile_accepts_titles_with_its_family(title):
    assert RoleTitleSignal.from_criteria(FINANCE).matches(title)


# C24 and C26: the judge labelled these rescued role-family discards valid.
@pytest.mark.parametrize("title", [
    "Senior Software Engineer (Backend) - AI/ML", "Senior ML Operations Engineer",
    "Senior Machine Learning Site Reliability Engineer", "FDE AI/ Solutions Architect (AI, Python/Data)",
])
def test_ml_profile_accepts_its_judge_valid_rescues(title):
    assert RoleTitleSignal.from_criteria(ML).matches(title)


@pytest.mark.parametrize("title", ["Senior Data Engineer (remote)", "Senior Software Engineer (Rust)", "Vacantes"])
def test_ml_profile_rejects_titles_without_its_family(title):
    assert not RoleTitleSignal.from_criteria(ML).matches(title)


def test_shared_words_form_the_core_and_family_nouns_never_count():
    signal = RoleTitleSignal.from_criteria(FINANCE)
    assert {"finance", "financial", "fp"} <= signal.words
    assert not {"manager", "analyst", "partner", "senior", "head", "of"} & signal.words


def test_without_shared_words_every_qualifier_counts():
    signal = RoleTitleSignal.from_criteria({"role_focus_terms": ["registered nurse"]})
    assert signal.words == frozenset({"registered"})
    assert signal.matches("Registered Midwife") and not signal.matches("Staff Nurse")


def test_a_whole_role_term_matches_even_without_core_words():
    signal = RoleTitleSignal.from_criteria({"role_focus_terms": ["registered nurse"]})
    assert signal.hits("Registered Nurse - Night Shift") == frozenset({"registered", "registered nurse"})


@pytest.mark.parametrize("criteria", [None, {}, {"role_focus_terms": "not a list"}, {"target_titles": [None, 3]}])
def test_profiles_without_role_terms_never_block_a_rescue(criteria):
    signal = RoleTitleSignal.from_criteria(criteria)
    assert not signal.configured
    assert signal.matches("Anything At All")


def test_short_signal_words_match_whole_words_only():
    signal = RoleTitleSignal.from_criteria(ML)
    assert "ai" in signal.words
    assert not signal.matches("Airline Operations Planner")


def test_a_huge_title_is_read_only_in_part():
    signal = RoleTitleSignal.from_criteria(FINANCE)
    assert not signal.matches("Operations " * 100 + "Finance")
