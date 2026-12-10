"""A title joining a qualifier of one role term to the noun of another passes the discovery prefilter."""

from __future__ import annotations

import pytest

from ultron.core.rules.lead_titles import recombines_lead_and_field
from ultron.core.rules.role_matching import recombines_role_terms

TERMS = ["full stack developer", "python developer", "data engineer", "ingeniero de datos", "backend developer",
         "software engineer"]


# Live (campaign E06): "Backend Engineer" and "Full Stack Engineer" postings at Fever, Stripe, Celonis and
# others were dropped before the role check for a profile with these terms.
@pytest.mark.parametrize("title", ["backend engineer", "full stack engineer", "ingeniero backend", "python engineer"])
def test_recombined_titles_pass(title):
    assert recombines_role_terms(title, TERMS)


@pytest.mark.parametrize("title", ["sales engineer", "mechanical engineer", "backend lead", "product designer", ""])
def test_a_noun_or_a_qualifier_alone_does_not_pass(title):
    assert not recombines_role_terms(title, TERMS)


def test_no_role_terms_means_no_match():
    assert not recombines_role_terms("backend engineer", [])


LEAD_TERMS = ["head of finance", "vice president of finance", "accounting manager", "senior fp&a analyst",
              "financial controller"]


# Live (A/B fin3): CoinsPaid's "Head of Accounting" was listed on a queried board and dropped before fetch for a
# profile listing "head of finance" and "accounting manager".
@pytest.mark.parametrize("title", ["Head of Accounting", "Head of FP&A (Remote)", "Vice President of Accounting",
                                   "Head of Accounting - EU"])
def test_the_lead_of_one_term_over_the_field_of_another_passes(title):
    assert recombines_lead_and_field(title, LEAD_TERMS)
    assert recombines_role_terms(title, LEAD_TERMS)


@pytest.mark.parametrize("title", ["Head of Product Development", "Head of Crypto Solutions", "Accounting Lead",
                                   "Head", "Director of Accounting", "Head of", ""])
def test_a_field_or_a_lead_outside_the_profile_terms_does_not_pass(title):
    assert not recombines_lead_and_field(title, LEAD_TERMS)


def test_without_a_lead_term_no_lead_title_passes():
    assert not recombines_lead_and_field("Head of Accounting", ["accounting manager", "finance manager"])


LEAD_CRITERIA = {"role_focus_terms": ["head of finance", "accounting manager"], "target_titles": ["Head of Finance"]}


# Codex (PR #255): the prefilter normalized "Head of Accounting - EU" to "head of accounting eu" before the lead-title
# check, so the suffix became part of the field and the posting was dropped.
@pytest.mark.parametrize("title", ["Head of Accounting", "Head of Accounting - EU", "Head of Accounting - Remote",
                                   "Head of Accounting | Berlin", "Head of Accounting (Remote)"])
def test_the_discovery_prefilter_admits_a_lead_title_with_a_suffix(title):
    from types import SimpleNamespace

    from ultron.core.discovery.prefilter import passes_coarse_prefilter
    from ultron.core.discovery.title_vocabulary import build_title_vocabulary
    from ultron.core.vocabulary import active_pack

    vocabulary = active_pack({"criteria": LEAD_CRITERIA})
    posting = SimpleNamespace(title=title, location="Berlin", remote_hint="")
    assert passes_coarse_prefilter(
        posting, title_vocabulary=build_title_vocabulary(LEAD_CRITERIA, vocabulary=vocabulary), vocabulary=vocabulary)


def test_the_discovery_prefilter_still_drops_a_lead_title_over_another_field():
    from types import SimpleNamespace

    from ultron.core.discovery.prefilter import passes_coarse_prefilter
    from ultron.core.discovery.title_vocabulary import build_title_vocabulary
    from ultron.core.vocabulary import active_pack

    vocabulary = active_pack({"criteria": LEAD_CRITERIA})
    posting = SimpleNamespace(title="Head of Product Development - EU", location="Berlin", remote_hint="")
    assert not passes_coarse_prefilter(
        posting, title_vocabulary=build_title_vocabulary(LEAD_CRITERIA, vocabulary=vocabulary), vocabulary=vocabulary)
