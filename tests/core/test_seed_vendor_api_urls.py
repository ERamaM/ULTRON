"""Vendor API and app URLs give the tenant's board, never a fixed path segment (audit finding)."""

from __future__ import annotations

import pytest

from ultron.core.ats.registry import extract_seed_from_url


@pytest.mark.parametrize(("url", "vendor", "board"), [
    ("https://api.lever.co/v0/postings/acme?mode=json", "lever", "acme"),
    ("https://api.eu.lever.co/v0/postings/Acme", "lever", "Acme"),
    ("https://api.ashbyhq.com/posting-api/job-board/acme", "ashby", "acme"),
    ("https://apply.workable.com/api/v1/widget/accounts/acme", "workable", "acme"),
])
def test_api_url_gives_the_tenant_board(url, vendor, board):
    seed = extract_seed_from_url(url, "")
    assert seed is not None and (seed.ats, seed.board_identifier) == (vendor, board)


@pytest.mark.parametrize("url", [
    "https://api.lever.co/v1/other",
    "https://api.ashbyhq.com/other/acme",
    "https://apply.workable.com/api/v3/accounts",
    "https://app.jobvite.com/CompanyJobs/Careers.aspx?c=qOW9VfwH",
])
def test_unrecognised_api_or_app_url_is_no_board(url):
    assert extract_seed_from_url(url, "") is None


@pytest.mark.parametrize("base_url", [
    "https://jobs.ashbyhq.com/",
    "https://api.ashbyhq.com/posting-api/job-board/",
])
@pytest.mark.parametrize("token", ["example%2Bcareers", "example%2Fcareers", "jobs"])
def test_ashby_board_urls_reject_unsupported_board_tokens(base_url, token):
    assert extract_seed_from_url(base_url + token, "") is None
