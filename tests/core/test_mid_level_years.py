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
    ("experience: 4+ years", True),
    # Codex review of #173: a year count that is not about experience settles nothing.
    ("our company was founded 3 years ago", False),
    ("founded 12 years ago; 3+ years of experience", False),
    ("5+ years of experience", False),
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
