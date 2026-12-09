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


FPNA_CRITERIA = {
    "role_focus_terms": ["finance manager", "financial controller", "head of finance", "accounting manager"],
    "target_titles": ["Finance Manager", "Financial Controller", "Senior Financial Analyst"],
    "seniority": {"required": True, "preferred_terms": ["senior", "manager", "controller", "head"]},
}


def test_finance_and_financial_are_one_word_before_a_role_noun():
    terms = expand_role_terms(["finance director", "financial controller", "head of finance"])
    assert {"financial director", "finance controller"} <= set(terms)
    assert "head of financial" not in terms  # only the modifier form varies ("Head of Financial Crime" is not finance)


@pytest.mark.parametrize("title", ["Financial Director", "Finance Director", "Finance Controller"])
def test_prefilter_and_demand_admit_finance_leadership_titles(title):
    from types import SimpleNamespace

    from ultron.core.discovery.demand import RoleFamilyTitles
    from ultron.core.discovery.prefilter import passes_coarse_prefilter
    from ultron.core.discovery.title_vocabulary import build_title_vocabulary
    from ultron.core.vocabulary import active_pack

    profile = {"criteria": FPNA_CRITERIA}
    vocabulary = active_pack(profile)
    posting = SimpleNamespace(title=title, location="Remote", remote_hint="remote")
    assert passes_coarse_prefilter(posting, title_vocabulary=build_title_vocabulary(FPNA_CRITERIA, vocabulary=vocabulary),
                                   vocabulary=vocabulary)
    assert RoleFamilyTitles.from_profile(profile).matches(title)


@pytest.mark.parametrize("title", ["Sales Director", "Director of Engineering", "VP Sales"])
def test_prefilter_still_drops_other_directors(title):
    from types import SimpleNamespace

    from ultron.core.discovery.prefilter import passes_coarse_prefilter
    from ultron.core.discovery.title_vocabulary import build_title_vocabulary
    from ultron.core.vocabulary import active_pack

    vocabulary = active_pack({"criteria": FPNA_CRITERIA})
    posting = SimpleNamespace(title=title, location="Remote", remote_hint="remote")
    assert not passes_coarse_prefilter(
        posting, title_vocabulary=build_title_vocabulary(FPNA_CRITERIA, vocabulary=vocabulary), vocabulary=vocabulary)
