"""Profile role signals match whole terms, and a profile's own level words are never disallowed titles."""

from __future__ import annotations

import pytest

from ultron.core.rules.role_matching import is_senior_title, role_ambiguity_detected, score_role_family


def test_short_signal_terms_do_not_match_inside_words():
    with_lookalikes = "You will maintain monthly reports and need the ability to work in detail."
    without = "You will keep monthly reports and work in detail."
    terms = (["data analyst", "business analyst"], ["ai", "bi", "sql"])
    assert score_role_family("Financial Analyst", with_lookalikes, *terms) == score_role_family(
        "Financial Analyst", without, *terms)


def test_signal_terms_still_match_as_whole_words():
    _, hits = score_role_family(
        "Data Analyst", "You will build BI dashboards in SQL.", ["data analyst"], ["bi", "sql"])
    assert "body:ai_ml_signals" in hits


def test_ambiguity_terms_match_whole_words_only():
    assert not role_ambiguity_detected(0, "We leverage cloud storage", ["rag"])
    assert role_ambiguity_detected(0, "We build RAG pipelines", [" rag "])
    assert role_ambiguity_detected(0, "We build RAGs and dashboards", ["rag"])


PREFERRED = ["senior", "sr.", "staff", "principal", "lead", "distinguished"]
EXCLUDED = ["intern", "junior", "graduate", "entry"]


@pytest.mark.parametrize("title", [
    "Sr Machine Learning Engineer", "SR ML Engineer", "Machine Learning Engineer Sr", "Sr. Machine Learning Engineer",
])
def test_abbreviated_level_matches_with_or_without_the_period(title):
    assert is_senior_title(title, ["machine learning engineer"], level_terms=PREFERRED, excluded_level_terms=EXCLUDED)


def test_profile_level_word_is_not_a_disallowed_title():
    assert is_senior_title("Finance Manager", ["financial controller"], level_terms=["manager", "head"])
    assert not is_senior_title("Finance Manager", ["financial controller"], level_terms=["senior"])
