"""A title joining a qualifier of one role term to the noun of another passes the discovery prefilter."""

from __future__ import annotations

import pytest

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
