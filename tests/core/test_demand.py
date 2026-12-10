"""Demand-pull discovery: role-family titles, the boards role-family candidates point to, and feed hint gating."""

from __future__ import annotations

import pytest

from ultron.core.discovery.demand import (
    RoleFamilyTitles,
    candidate_title,
    demand_board_keys,
    demanded_hint,
    has_board_evidence,
)
from ultron.profiles import store as profiles

FINANCE = {"criteria": {
    "vocabulary_packs": [],
    "sectors": ["finance"],
    "role_focus_terms": ["finance manager", "financial controller", "fp&a manager", "head of finance",
                         "finance business partner"],
    "target_titles": ["Senior Financial Analyst", "Senior FP&A Analyst", "Accounting Manager"],
    "role_signal_terms": ["fp&a", "forecasting", "sap", "ifrs"],
}}


@pytest.fixture
def finance() -> RoleFamilyTitles:
    return RoleFamilyTitles.from_profile(FINANCE)


@pytest.mark.parametrize("title", [
    "Senior Financial Analyst (FP&A)",  # PVcase (campaign C27, live runs u1-u3)
    "Senior Financial Data Analyst / FP&A Business Partner",  # iSpeedToLead: family noun + signal term
    "Head of Strategic Finance",  # SafetyWing: a synonym of head of finance
    "Financial Controller Lead",
    "Finance Manager, GTM",
    "Manager, Strategic Finance (GTM & Revenue)",  # a role term with its words reordered
])
def test_role_family_titles_that_led_to_valid_rows_match(finance, title):
    assert finance.matches(title)


@pytest.mark.parametrize("title", [
    "", "Business Development Manager (m/w/d) | Start ASAP", "Financial Compliance Lead",
    "Revenue Operations Manager", "Senior Collections Specialist",
])
def test_other_titles_do_not_match(finance, title):
    assert not finance.matches(title)


def test_a_vocabulary_pack_profile_also_takes_its_coarse_family_titles():
    profiles.install_example()
    titles = RoleFamilyTitles.from_profile(profiles.load_profile(profiles.EXAMPLE_SLUG))
    assert titles.title_vocabulary.ai_profile
    assert titles.matches("Senior Machine Learning Engineer")
    assert not titles.matches("Office Manager")


def test_demand_boards_come_from_the_candidates_own_ats_urls(finance):
    rows = [
        {"source_type": "web_search", "hit_title": "Finance Manager", "source_url": "https://jobs.ashbyhq.com/acme/1"},
        {"source_type": "feed:remotive", "ats_title": "Financial Controller",
         "source_url": "https://boards.greenhouse.io/beta/jobs/9"},
        # Off-family title, a board candidate discover built itself, and a page on no ATS: no demand board.
        {"source_type": "web_search", "hit_title": "Office Manager", "source_url": "https://jobs.lever.co/gamma/1"},
        {"source_type": "ats_api", "ats_title": "Finance Manager", "source_url": "https://jobs.lever.co/delta/2"},
        {"source_type": "web_search", "hit_title": "Finance Manager", "source_url": "https://careers.acme.com/1"},
    ]
    assert demand_board_keys(rows, finance) == frozenset({"ashby:acme", "greenhouse:beta"})


def test_candidate_title_prefers_the_ats_title():
    assert candidate_title({"ats_title": " A ", "hit_title": "B"}) == "A"
    assert candidate_title({"hit_title": "B"}) == "B"
    assert candidate_title({}) == ""


def test_feed_hints_are_verified_with_a_board_a_domain_or_a_role_family_posting(finance):
    assert has_board_evidence({"company": "Acme", "domain": "acme.com"})
    assert not has_board_evidence({"company": "Acme", "domain": " ", "title": "Finance Manager"})
    assert demanded_hint({"company": "Acme", "careers_url": "https://acme.com/careers"}, finance)
    assert demanded_hint({"company": "Acme", "title": "Finance Manager"}, finance)
    assert not demanded_hint({"company": "Acme", "title": "Sales Director"}, finance)
    assert not demanded_hint({"company": "Acme"}, finance)


def test_a_board_alias_is_not_positive_evidence_for_speculative_board_demand():
    titles = RoleFamilyTitles.from_profile({"criteria": {
        "role_focus_terms": ["energy demand planner"],
        "role_ambiguity_terms": ["planner", "operations"],
        "exclusion_terms": ["construction"],
    }, "query_templates": {"titles": ["System Load Planner", "Construction Planner", "Recruiting Coordinator"]}})

    assert titles.matches_board_alias("Sr. Planner L4")
    assert titles.matches_board_alias("System Load Planner")
    assert not titles.matches_board_alias("Operations II")
    assert not titles.matches_board_alias("Event Planner")
    assert not titles.matches_board_alias("Construction Planner")
    assert not titles.matches_board_alias("Recruiting Coordinator")
    assert not titles.matches("Planner II")
    assert titles.keeps_board_listing_open("Planner II")
    assert not demand_board_keys([{"hit_title": "Planner II", "source_url": "https://jobs.lever.co/example/1"}], titles)
