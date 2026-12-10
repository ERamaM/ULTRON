"""Local lexical-semantic recall scores titles against the profile's own role terms."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ultron.core.decision.semantic_recall import SemanticRecall, words_match

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "profiles"


def _criteria(name: str) -> dict:
    return yaml.safe_load((FIXTURES / name).read_text(encoding="utf-8"))["criteria"]


@pytest.fixture(scope="module")
def recall() -> SemanticRecall:
    titles = ["Senior Backend Engineer", "Senior Account Executive", "Strategic Finance Partner", "Registered Nurse",
              "Senior Accountant", "Commercial Controlling Lead", "Product Manager", "Senior Data Engineer"]
    return SemanticRecall(_criteria("finance-fpna-remote-eu.yaml"), titles)


@pytest.mark.parametrize(("word", "other", "expected"), [
    ("finance", "financial", True),
    ("accountant", "accounting", True),
    ("controlling", "controller", True),
    ("financiero", "financial", True),
    ("engineer", "engineering", True),
    ("fp", "fp", True),
    ("fintech", "finance", False),
    ("plan", "planning", False),
    ("nurse", "nursing", False),
])
def test_words_match_on_a_long_shared_prefix(word, other, expected):
    assert words_match(word, other) is expected


def test_core_word_in_title_matches_without_description(recall):
    match = recall.match("Strategic Finance Partner", "Work with leadership on strategy.")
    assert match is not None
    assert match.title_words == ("finance",)
    assert "finance" in match.reason()


@pytest.mark.parametrize(("title", "body"), [
    ("Senior Accountant", "Own the month-end close and reconciliations under IFRS and GAAP."),
    ("Commercial Controlling Lead", "Commercial controlling: budgeting, forecasting and P&L analysis."),
])
def test_related_word_needs_profile_terms_in_the_description(recall, title, body):
    assert recall.match(title, body) is not None
    assert recall.match(title, "Join a friendly team.") is None


@pytest.mark.parametrize(("title", "body"), [
    ("Senior Backend Engineer", "Build budgeting and forecasting APIs for finance teams; month-end close automation."),
    ("Registered Nurse", "Patient care in our clinic."),
    ("Senior Account Executive", "Close new business, own the sales pipeline and quota."),
    ("HR Business Partner", "Partner with managers on talent and performance reviews."),
])
def test_unrelated_titles_do_not_match(recall, title, body):
    assert recall.match(title, body) is None


def test_scores_are_deterministic_and_bounded(recall):
    first = recall.match("Strategic Finance Partner", "Forecasting and cash flow.")
    again = recall.match("Strategic Finance Partner", "Forecasting and cash flow.")
    assert first == again
    assert 0 < first.score <= 1


def test_profile_without_role_terms_never_matches():
    recall = SemanticRecall({}, ["Finance Manager"])
    assert not recall.configured
    assert recall.match("Finance Manager", "budgeting") is None


def test_long_fields_are_bounded(recall):
    assert recall.match("x " * 50_000 + "Finance", "budgeting " * 50_000) is None


@pytest.mark.parametrize("title", ["Finance Platform Engineer", "Senior Software Engineer, Finance Systems"])
def test_another_familys_role_noun_does_not_match(recall, title):
    assert recall.match(title, "Budgeting, forecasting and month-end close tooling.") is None


@pytest.mark.parametrize("title", ["Junior Accountant", "Finance Intern", "Accounting Assistant"])
def test_profile_exclusions_never_match(recall, title):
    assert recall.match(title, "Own the month-end close under IFRS and GAAP.") is None


def test_exclusion_terms_of_the_profile_are_read():
    recall = SemanticRecall({"target_titles": ["Finance Manager", "Financial Controller"],
                             "exclusion_terms": ["strategic"]})
    assert recall.match("Corporate Finance Manager") is not None
    assert recall.match("Strategic Finance Manager") is None


def test_a_word_common_in_the_run_still_marks_a_core_match():
    titles = [f"Finance Manager {n}" for n in range(30)] + [f"Software Engineer {n}" for n in range(70)]
    recall = SemanticRecall(_criteria("finance-fpna-remote-eu.yaml"), titles)
    assert recall.match("Strategic Finance Partner", "Work with leadership on strategy.") is not None


def test_a_lead_over_a_profile_field_needs_no_description_terms(recall):
    # "Head of Accounting": "head of finance" leads, "accounting manager" gives the field (A/B fin3, CoinsPaid).
    match = recall.match("Head of Accounting")
    assert match is not None and match.title_words == ("accounting",) and match.body_terms == ()
    assert recall.match("Accounting Lead") is None  # only a related word: the description must name two terms
