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
    # Session ab-mat1: a posting URL with no place segment still spells its title.
    ("https://acme.wd1.myworkdayjobs.com/es/Acme/job/Process-Engineer--m-f-d-_R0027731", ("Process Engineer - m f d", "")),
    ("https://acme.wd1.myworkdayjobs.com/Acme/job/Madrid", ("", "")),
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


# Campaign E16 judge: Workday rows with an empty body were shown as unsure, and the postings were closed.
def test_bodiless_workday_posting_is_a_fetch_failure():
    from ultron.stages.fetch import is_bodiless_workday_posting

    empty = ExtractedJob(apply_url=ROVI, domain="rovi.wd3.myworkdayjobs.com", title="Accountant", body_text="")
    described = ExtractedJob(apply_url=ROVI, domain="rovi.wd3.myworkdayjobs.com", title="Accountant",
                             body_text="Responsibilities: monthly close and reconciliations. " * 5)
    other = ExtractedJob(apply_url="https://example.com/jobs/1", domain="example.com", title="Accountant", body_text="")
    assert is_bodiless_workday_posting(ROVI, empty)
    assert not is_bodiless_workday_posting(ROVI, described)
    assert not is_bodiless_workday_posting("https://example.com/jobs/1", other)



# Codex review of #179: a short closure notice is closure evidence, not an empty page.
def test_short_workday_closure_notice_stays_a_closed_job():
    from ultron.stages.fetch import is_bodiless_workday_posting

    closed = ExtractedJob(apply_url=ROVI, domain="rovi.wd3.myworkdayjobs.com", title="Accountant",
                          body_text="This job is no longer available.")
    assert not is_bodiless_workday_posting(ROVI, closed)


# Session ab-mat1: a web find on a Workday posting URL with no place segment ("/job/<title>_<requisition>") kept an
# empty body, so a posting the vendor no longer served reached the shortlist.
def test_bodiless_workday_posting_without_a_place_segment_is_a_fetch_failure():
    from ultron.stages.fetch import is_bodiless_workday_posting

    url = "https://acme.wd1.myworkdayjobs.com/es/Acme/job/Process-Engineer--m-f-d-_R0027731"
    empty = ExtractedJob(apply_url=url, domain="acme.wd1.myworkdayjobs.com", title="Process Engineer", body_text="")
    assert is_bodiless_workday_posting(url, empty)
