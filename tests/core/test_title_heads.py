"""A title headed by another family's role is never kept or rescued by a profile word that only modifies it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ultron.core.rules.role_matching import is_allowed_family, score_role_family
from ultron.core.rules.title_heads import other_family_head
from ultron.stages.filter import classify_postings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FINANCE_TERMS = ("finance manager", "head of finance", "accounting manager", "finance business partner",
                 "Senior Financial Analyst")
FINANCE_SIGNALS = ("fp&a", "netsuite", "budgeting", "forecasting", "month-end close")
FINANCE_BODY = "You will own budgeting, forecasting, FP&A reporting and the month-end close in NetSuite."


@pytest.mark.parametrize(("title", "head"), [
    ("Account Executive - CFO Solutions", "account executive"),
    ("Partnerships Manager - CFO Solutions", "partnerships manager"),
    ("NetSuite Administrator", "administrator"),
    ("Salesforce/NetSuite Engineering Manager, Commercial Systems", "engineering manager"),
    ("Business Development Manager - Bridging Finance - South West", "business development manager"),
    ("Finance Systems Engineer II", "engineer"),
    ("Spanish-speaking SDR (Fintech)", "sdr"),
])
def test_another_familys_head_role_is_found_for_a_finance_profile(title, head):
    assert other_family_head(title, FINANCE_TERMS) == head


@pytest.mark.parametrize("title", [
    "Senior Financial Manager, Partnerships",
    "Financial Systems Senior Manager (NetSuite)",
    "Finance Business Partner Manager (Sales & Marketing)",
    "Revenue Accounting Manager - Software Industry, IFRS 15, NetSuite",
    "Controlling Manager",
    "Head of Finance",
    "",
])
def test_a_title_headed_by_the_profiles_own_role_has_no_other_family_head(title):
    assert other_family_head(title, FINANCE_TERMS) == ""


def test_a_family_the_profile_targets_yields_as_a_whole():
    backend = ("backend engineer", "python developer")
    assert other_family_head("Platform Engineer", backend) == ""
    assert other_family_head("NetSuite Administrator", backend) == ""  # the engineering family is the profile's
    assert other_family_head("Account Executive, Developer Tools", backend) == "account executive"
    sales = ("account executive", "sales manager")
    assert other_family_head("Enterprise Account Executive - Finance", sales) == ""
    assert other_family_head("Data Engineer", sales) == "engineer"


def test_a_profile_without_role_terms_reads_no_head():
    assert other_family_head("Account Executive", ()) == ""
    assert other_family_head("Account Executive", ("", "  ")) == ""


def test_a_modifier_word_no_longer_passes_the_role_family():
    score, signals = score_role_family("Account Executive - CFO Solutions", FINANCE_BODY,
                                       allowed_terms=FINANCE_TERMS, strong_signal_terms=FINANCE_SIGNALS)
    assert score == 0 and signals[0] == "other_family_head:account executive"
    assert not is_allowed_family("Salesforce/NetSuite Engineering Manager", FINANCE_BODY,
                                 allowed_terms=FINANCE_TERMS, strong_signal_terms=FINANCE_SIGNALS)
    # The profile's own titles keep passing, whatever their trailing segment says.
    assert is_allowed_family("Senior Financial Manager, Partnerships", FINANCE_BODY,
                             allowed_terms=FINANCE_TERMS, strong_signal_terms=FINANCE_SIGNALS)
    # A negative score stays negative: the clamp only removes a pass.
    low, _ = score_role_family("Junior Account Executive", "Hit your sales quota.", allowed_terms=FINANCE_TERMS)
    assert low <= 0


def _posting(identity: str, title: str) -> dict:
    url = f"https://job-boards.greenhouse.io/acme/jobs/{identity}"
    body = ("Fully remote within Europe. " + FINANCE_BODY + " Senior role. Apply now. ") * 2
    job = {"apply_url": url, "domain": "job-boards.greenhouse.io", "title": title, "company": "Acme",
           "location": "Remote - Europe", "remote_text": "Remote - Europe", "body_text": body, "apply_available": True}
    return {"identity_key": f"greenhouse:acme:{identity}", "candidate": {"source_type": "ats_api"}, "job": job}


def test_the_filter_sends_no_other_family_title_to_the_agent():
    profile = yaml.safe_load((FIXTURES / "profiles" / "finance-fpna-remote-eu.yaml").read_text(encoding="utf-8"))
    profile["criteria"]["role_signal_terms"] = [*profile["criteria"].get("role_signal_terms", []), "netsuite", "cfo"]
    rows = [_posting("1", "NetSuite Administrator"), _posting("2", "Account Executive - CFO Solutions"),
            _posting("3", "Senior Finance Manager")]
    kept, ambiguous, discarded, _reasons = classify_postings(rows, profile, 50)
    evaluated = {entry["identity_key"] for entry in (*kept, *ambiguous)}
    assert evaluated == {"greenhouse:acme:3"}
    assert {entry["identity_key"] for entry in discarded} == {"greenhouse:acme:1", "greenhouse:acme:2"}


def test_a_profile_whose_terms_name_no_family_noun_reads_no_head_in_scoring():
    # "QA" names no family noun: the evaluator cannot tell which family heads a title, so the rule is off.
    body = "Own QA automation and testing for the platform."
    assert is_allowed_family("Senior Software Engineer", body, ["QA", "L4"], ["qa", "testing", "automation"])


def test_a_head_without_a_profile_word_in_the_title_keeps_its_body_evidence():
    # An alliances profile names no listed head, but "Partner Manager" carries none of its words either: the rule
    # only stops a pass that a modifier word gave, so the body evidence still counts.
    terms, signals = ["channel manager", "alliances manager"], ["channel", "alliances", "partner ecosystem"]
    body = "Grow our channel partner ecosystem and alliances."
    assert is_allowed_family("Partner Manager", body, terms, signals)


def test_a_dash_after_a_space_ends_the_main_segment_but_a_hyphenated_word_does_not():
    assert other_family_head("NetSuite Engineer -end-to-end ownership", FINANCE_TERMS) == "engineer"
    assert other_family_head("Full-Stack Developer", FINANCE_TERMS) == "developer"
    assert other_family_head("Finance Manager -Remote", FINANCE_TERMS) == ""


@pytest.mark.parametrize(("terms", "title"), [
    (("software engineers",), "Platform Engineer"),
    (("account executives",), "Enterprise Account Executive"),
])
def test_a_plural_profile_term_names_its_own_family(terms, title):
    assert other_family_head(title, terms) == ""
