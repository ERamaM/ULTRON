"""A Workday page the API did not describe takes its title and place from the posting URL."""

from __future__ import annotations

import pytest

from ultron.core.ats.clients.workday import posting_hints_from_url
from ultron.core.models import ExtractedJob
from ultron.stages.fetch import _spell_workday_url

ROVI = "https://rovi.wd3.myworkdayjobs.com/es/ROVI_Careers/job/Madrid/Accountant_JR-0000001196"


@pytest.mark.parametrize(("url", "hints"), [
    (ROVI, ("Accountant", "Madrid")),
    ("https://weir.wd3.myworkdayjobs.com/Weir_External_Careers/job/Fort-Worth/Senior-Accountant--Financial-Reporting_R0040054",
     ("Senior Accountant - Financial Reporting", "Fort Worth")),
    ("https://selinc.wd1.myworkdayjobs.com/en-US/SEL/job/Spain---Madrid/Accountant_2025-18158", ("Accountant", "Spain - Madrid")),
    ("https://acme.wd1.myworkdayjobs.com/en-US/site", ("", "")),
    ("https://example.com/job/Madrid/Accountant_R1", ("", "")),
])
def test_posting_hints_from_url(url, hints):
    assert posting_hints_from_url(url) == hints


# Live (campaign E16): with the Workday API blocked, Madrid accountant postings kept the page title
# "Careers - rovi.wd3.myworkdayjobs.com" and were discarded as another role family.
def test_placeholder_title_is_replaced_from_the_url():
    job = ExtractedJob(apply_url=ROVI, domain="rovi.wd3.myworkdayjobs.com", title="Careers - rovi.wd3.myworkdayjobs.com")
    _spell_workday_url(job, ROVI)
    assert (job.title, job.location) == ("Accountant", "Madrid")


def test_a_real_title_is_kept():
    job = ExtractedJob(apply_url=ROVI, domain="rovi.wd3.myworkdayjobs.com", title="Contable", location="Alcobendas")
    _spell_workday_url(job, ROVI)
    assert (job.title, job.location) == ("Contable", "Alcobendas")
