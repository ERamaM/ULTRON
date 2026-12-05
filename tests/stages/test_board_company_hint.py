"""A web find on an ATS host takes its company name from the board slug, not from the host label."""

from __future__ import annotations

import pytest

from ultron.core.ats.registry import board_company_hint, parse_ats_page
from ultron.core.models import JobRawPage


@pytest.mark.parametrize(("url", "expected"), [
    ("https://job-boards.greenhouse.io/offerup/jobs/8355872", "Offerup"),
    ("https://jobs.ashbyhq.com/addi/d28cab1f-fb41-42b8-af71-4c9bf1c8913d", "Addi"),
    # Workday boards are a host path and Occupop boards an opaque token: neither spells a name.
    ("https://wd5.myworkdaysite.com/en-US/recruiting/easyservice/bon_secours_careers/job/Cork/Nurse_R1", ""),
    ("https://api.occupop.com/shared/job/abc123", ""),
    ("https://www.example.com/careers/1", ""),
])
def test_board_company_hint(url, expected):
    assert board_company_hint(url) == expected


# Live (campaign E10): seven Greenhouse web finds showed the company "Job Boards", the host label of
# job-boards.greenhouse.io, because the page names no company the extractor reads.
def test_the_hint_replaces_the_host_label():
    url = "https://job-boards.greenhouse.io/abinbev/jobs/8147553002"
    html = "<html><head><title>Job Application</title></head><body><h1>Data Analyst</h1><p>Bogota</p></body></html>"
    page = JobRawPage(url=url, final_url=url, status_code=200, html=html)
    assert parse_ats_page(page, ats_hints={"company": ""}).company == "Job Boards"
    assert parse_ats_page(page, ats_hints={"company": board_company_hint(url)}).company == "Abinbev"
