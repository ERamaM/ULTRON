"""A posting that asks only mid-level years of experience is not seniority-ambiguous for a senior profile."""

from __future__ import annotations

import pytest

from ultron.core.models import ExtractedJob
from ultron.core.rules.classification_signals import build_classification_signals
from ultron.core.rules.seniority_levels import asks_only_mid_level_years


@pytest.mark.parametrize(("text", "expected"), [
    ("3+ years of experience", True),
    ("3-5 years of experience", True),
    ("3–6 years of hands-on work", True),
    ("2 to 4 años de experiencia", True),
    # Campaign C24: Spanish and English ranges joined by "y"/"and", and "N+ years of <field>".
    ("experiencia de entre 3 y 5 años en proyectos de machine learning.", True),
    ("between 2 and 4 years of experience in data engineering", True),
    ("4+ years of backend/fullstack software engineering; 1+ year shipping LLM features", True),
    ("entre 3 y 8 años de experiencia", False),
    ("experience: 4+ years", True),
    # Codex review of #173: a year count that is not about experience settles nothing.
    ("our company was founded 3 years ago", False),
    ("we have enjoyed 3 years of growth", False),  # Codex review of #210: company history
    ("founded 12 years ago; 3+ years of experience", False),
    ("5+ years of experience", False),
    ("2.5 years of experience", True),
    ("2.5–5.5 years of experience", True),
    ("entre 2,5 y 6,5 años de experiencia", False),
    ("3+ years required; 7+ years preferred", False),
    ("10 years", False),
    ("no experience requirement", False),
])
def test_asks_only_mid_level_years(text, expected):
    assert asks_only_mid_level_years(text) is expected


# Live (campaign E14): untitled data roles asking "3+ years" were shown as unsure because the body says "ownership".
def test_untitled_mid_level_role_with_soft_senior_words_is_not_ambiguous():
    def signals(body):
        job = ExtractedJob(url="https://example.com/j/1", apply_url="https://example.com/j/1", domain="example.com",
                           title="Data Engineer", company="Acme", body_text=body)
        return build_classification_signals(job)

    assert not signals("You take ownership of pipelines. 3+ years of experience with Spark.").seniority_ambiguous
    assert signals("You take ownership of pipelines. 6+ years of experience with Spark.").seniority_ambiguous


@pytest.mark.parametrize(("title", "body", "expected"), [
    ("AI Engineer", "4+ years of backend engineering and 1+ year shipping LLM features.", True),
    ("Machine Learning Engineer", "Experiencia de entre 3 y 5 años en Machine Learning.", True),
    ("Senior AI Engineer", "4+ years of backend engineering.", False),  # the title names a senior level
    ("ML Engineer", "6+ years of experience building ML systems.", False),
    ("ML Engineer", "You will own the ranking stack.", False),  # no stated requirement
])
def test_is_mid_level_posting(title, body, expected):
    from ultron.core.rules.seniority_levels import is_mid_level_posting

    assert is_mid_level_posting(title, body, ("senior", "staff", "lead")) is expected


@pytest.mark.parametrize(("terms", "expected"), [
    (["senior", "staff", "principal", "lead"], True),
    (["Senior"], True),
    (["mid", "intermediate"], False),  # Codex review of #210: a mid-level profile wants these postings
    (["mid", "senior"], False),
    (["junior", "senior"], False),
    (["junior", "graduate"], False),
    ([], False),
])
def test_targets_senior_level(terms, expected):
    from ultron.core.rules.seniority_levels import targets_senior_level

    assert targets_senior_level(terms) is expected
