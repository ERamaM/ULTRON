"""A company name spelled from a board slug drops a vendor's numeric disambiguator (campaign C25)."""

from __future__ import annotations

import pytest

from ultron.core.ats.registry import board_company_hint, extract_seed_from_url


@pytest.mark.parametrize(("url", "company"), [
    ("https://apply.workable.com/bask-health-1/j/007CBE9F1D", "Bask Health"),
    ("https://jobs.smartrecruiters.com/Netcompany1/744000153689480-junior-java-developer", "Netcompany"),
    ("https://job-boards.greenhouse.io/offerup/jobs/1", "Offerup"),
    ("https://jobs.lever.co/plus500/abc", "Plus500"),  # several digits are part of the name
    ("https://jobs.lever.co/web3/abc", "Web3"),  # a short word keeps its digit
])
def test_board_company_hint_drops_a_numeric_disambiguator(url, company):
    assert board_company_hint(url) == company


def test_a_seed_without_a_company_hint_gets_the_clean_name():
    seed = extract_seed_from_url("https://apply.workable.com/soprasteria1/j/ABC123", "")
    assert seed is not None and seed.company == "Soprasteria"
