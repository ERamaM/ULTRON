"""A Himalayas feed copy of a posting the employer's own board lists in the same run is dropped before evaluation."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ultron.stages.feed_listing import employer_copies
from ultron.stages.filter import EMPLOYER_COPY_REASON, SAME_TEXT_COPY_REASON, classify_postings
from ultron.stages.posting_copies import same_text_copies

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
BODY = (
    "We are a fully remote company hiring across Europe. You will own the monthly forecast, the budget, "
    "variance analysis and the month-end close, and partner with leadership on financial planning. "
    "Remote within Europe. Apply now."
)


def _row(identity: str, company: str, title: str, *, feed: bool, location: str = "Remote - Europe") -> dict:
    tenant = (company.lower().split() or ["unknown"])[0]
    if feed:
        slug = title.lower().replace(" ", "-")
        url = f"https://himalayas.app/companies/{tenant}/jobs/{slug}"
        candidate = {"source_type": "feed:role_himalayas", "listing_url": url}
        domain = "himalayas.app"
    else:
        url = f"https://jobs.lever.co/{tenant}/{identity}"
        candidate = {"source_type": "ats_api"}
        domain = "jobs.lever.co"
    job = {"apply_url": url, "domain": domain, "title": title, "company": company, "location": location,
           "remote_text": location, "body_text": BODY, "apply_available": True}
    return {"identity_key": identity, "candidate": candidate, "job": job}


def test_a_feed_copy_with_the_employer_title_and_a_longer_company_name_is_found():
    rows = [
        _row("lever:acme:1", "Acme", "Head of Finance (m/f/d) - remote", feed=False),
        _row("url://himalayas/1", "Acme ERP Software", "Head of Finance (m/f/d) - remote", feed=True),
    ]
    assert employer_copies(rows) == {1: "lever:acme:1"}


def test_a_feed_title_with_an_appended_qualifier_is_the_employer_posting():
    rows = [
        _row("url://himalayas/1", "Acme", "Revenue Accounting Manager - Software Industry, IFRS 15", feed=True),
        _row("url://himalayas/2", "Acme", "Senior FP&A Manager (m/f/d) - Remote (Parental Cover)", feed=True),
        _row("lever:acme:1", "Acme", "Revenue Accounting Manager", feed=False),
        _row("lever:acme:2", "Acme", "Senior FP&A Manager (m/f/d) - Remote", feed=False),
    ]
    assert employer_copies(rows) == {0: "lever:acme:1", 1: "lever:acme:2"}


def test_other_roles_companies_and_one_word_titles_are_not_copies():
    rows = [
        _row("lever:acme:1", "Acme", "Finance Manager", feed=False),
        _row("lever:acme:2", "Acme", "Manager", feed=False),
        _row("url://himalayas/1", "Acme", "Finance Business Partner", feed=True),  # another role
        _row("url://himalayas/2", "Acmeco", "Finance Manager", feed=True),  # another company
        _row("url://himalayas/3", "Acme", "Manager - Tax", feed=True),  # a one-word title claims nothing
        _row("url://himalayas/4", "Acme", "Finance Manager Germany Office", feed=True),  # no separator
        _row("url://himalayas/5", "", "Finance Manager", feed=True),  # no company
    ]
    assert employer_copies(rows) == {}


def test_only_a_feed_listing_yields_never_a_web_find_or_another_board():
    web = _row("url://acme/1", "Acme", "Finance Manager", feed=False)
    web["candidate"] = {"source_type": "web_search"}
    rows = [
        _row("lever:acme:1", "Acme", "Finance Manager", feed=False),
        web,
        _row("greenhouse:acme:2", "Acme", "Finance Manager", feed=False),
    ]
    assert employer_copies(rows) == {}
    # A feed listing alone, with no employer posting, stays.
    assert employer_copies([_row("url://himalayas/1", "Acme", "Finance Manager", feed=True)]) == {}


def test_the_filter_discards_the_feed_copy_and_evaluates_the_employer_posting():
    profile = yaml.safe_load((FIXTURES / "profiles" / "finance-fpna-remote-eu.yaml").read_text(encoding="utf-8"))
    rows = [
        _row("url://himalayas/1", "Acme ERP Software", "Senior FP&A Manager", feed=True, location="Spain, Portugal"),
        _row("lever:acme:1", "Acme", "Senior FP&A Manager", feed=False),
    ]
    kept, ambiguous, discarded, reasons = classify_postings(rows, profile, 50)
    copy = [entry for entry in discarded if entry["reason"] == EMPLOYER_COPY_REASON]
    assert [entry["identity_key"] for entry in copy] == ["url://himalayas/1"]
    assert copy[0]["detail"] == "employer posting lever:acme:1" and copy[0]["stage"] == "pre_filter"
    assert reasons[EMPLOYER_COPY_REASON] == 1
    evaluated = [entry["identity_key"] for entry in (*kept, *ambiguous)]
    assert "url://himalayas/1" not in evaluated
    assert all(entry["identity_key"] != "lever:acme:1" for entry in discarded if entry["reason"] == EMPLOYER_COPY_REASON)


def test_the_filter_discards_a_same_text_copy_of_an_employer_posting():
    profile = yaml.safe_load((FIXTURES / "profiles" / "finance-fpna-remote-eu.yaml").read_text(encoding="utf-8"))
    first = _row("lever:acme:1", "Acme", "Finance Business Partner (Revenue & Product)", feed=False)
    second = _row("lever:acme:2", "Acme", "Finance Business Partner", feed=False)
    long_text = "\n".join(f"Duty {i}: own budgeting, forecasting and variance analysis for the business." for i in range(8))
    for row in (first, second):
        row["job"]["body_text"] = f"{row['job']['title']}\n{BODY}\n{long_text}"
    _kept, _ambiguous, discarded, reasons = classify_postings([first, second], profile, 50)
    copy = [entry for entry in discarded if entry["reason"] == SAME_TEXT_COPY_REASON]
    assert [(entry["identity_key"], entry["detail"]) for entry in copy] == [("lever:acme:2", "copy of lever:acme:1")]
    assert reasons[SAME_TEXT_COPY_REASON] == 1


def _finance_manager_pair(*, feed_first: bool) -> list[dict]:
    long_text = "\n".join(f"Duty {i}: own budgeting, forecasting and variance analysis for the business." for i in range(8))
    feed = _row("url://himalayas/1", "Acme", "Finance Manager", feed=True)
    employer = _row("lever:acme:1", "Acme", "Finance Manager", feed=False)
    for row in (feed, employer):
        row["job"]["body_text"] = f"{BODY}\n{long_text}"
    return [feed, employer] if feed_first else [employer, feed]


@pytest.mark.parametrize("feed_first", [True, False])
def test_the_employer_posting_survives_a_same_text_feed_listing_in_either_order(feed_first):
    profile = yaml.safe_load((FIXTURES / "profiles" / "finance-fpna-remote-eu.yaml").read_text(encoding="utf-8"))
    rows = _finance_manager_pair(feed_first=feed_first)
    _kept, _ambiguous, discarded, reasons = classify_postings(rows, profile, 50)
    copies = [(entry["identity_key"], entry["reason"]) for entry in discarded
              if entry["reason"] in {EMPLOYER_COPY_REASON, SAME_TEXT_COPY_REASON}]
    assert copies == [("url://himalayas/1", EMPLOYER_COPY_REASON)]
    assert reasons[SAME_TEXT_COPY_REASON] == 0


@pytest.mark.parametrize("feed_first", [True, False])
def test_a_same_text_pair_keeps_the_employer_posting_as_the_original(feed_first):
    rows = _finance_manager_pair(feed_first=feed_first)
    feed_index = 0 if feed_first else 1
    assert same_text_copies(rows) == {feed_index: "lever:acme:1"}
    assert same_text_copies(rows, skip={feed_index}) == {}
