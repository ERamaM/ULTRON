"""The top finance role's names match a profile that lists "head of finance" (campaign C27)."""

import pytest

from ultron.core.rules.role_matching import score_role_family
from ultron.core.rules.title_synonyms import expand_role_terms

FINANCE_TERMS = ["finance manager", "financial controller", "head of finance", "accounting manager"]


@pytest.mark.parametrize("title", [
    "Finance Director",
    "Chief Financial Officer (Remote)",
    "Head of Strategic Finance",
    "VP of Finance",
    "Director Financiero",
])
def test_top_finance_titles_match_head_of_finance(title):
    score, signals = score_role_family(title, "budgeting and forecasting", allowed_terms=FINANCE_TERMS)
    assert score > 0
    assert any(signal.startswith("title:") for signal in signals)


def test_unrelated_titles_still_do_not_match():
    for title in ("Senior Software Engineer", "Operations Manager", "Sales Director"):
        _score, signals = score_role_family(title, "", allowed_terms=FINANCE_TERMS)
        assert not any(signal.startswith("title:") for signal in signals), title


def test_group_expands_only_for_a_member_term():
    assert "chief financial officer" in expand_role_terms(["head of finance"])
    assert "chief financial officer" not in expand_role_terms(["finance manager"])
