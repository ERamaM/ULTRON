"""Visible and machine-readable facts must belong to this particular vacancy."""

from __future__ import annotations

import json

import pytest

from ultron.core.discovery.employer_routes import confirms_employer_detail
from ultron.core.extractors.base import parse_generic, recover_structured_body
from ultron.core.models import JobRawPage
from ultron.stages.fetch import PostingFetch, posting_status

HOST = "https://careers.example.org"
URL = HOST + "/offers/39127"
TITLE = "Community Programme Coordinator"
TASKS = (
    "Organize workshops, coordinate with project partners and review schedules with participating schools. "
    "Maintain accurate records and mentor new volunteers. "
)
EXPIRED = '<time itemprop="validThrough" datetime="2020-03-15">March</time>'
OFFICE = """
    <section itemprop="jobLocation" itemscope itemtype="http://schema.org/Place">
      <div itemprop="address" itemscope itemtype="https://schema.org/PostalAddress">
        <meta itemprop="addressLocality" content="Porto">
        <meta itemprop="addressCountry" content="PT">
      </div>
    </section>
"""
REGION = """
    <span itemprop="applicantLocationRequirements" itemscope itemtype="https://schema.org/Country">
      <meta itemprop="name" content="Canada">
    </span>
"""


def mark(body, *, url="/offers/39127", title=TITLE, scope=""):
    link = f'<link itemprop="url" href="{url}">' if url is not None else ""
    return (
        f'<article itemscope itemtype="https://schema.org/JobPosting" {scope}>'
        f'<h1 itemprop="title">{title}</h1>{link}{body}</article>'
    )


def parse(html, url=URL):
    page = JobRawPage(url=url, final_url=url, html=html, status_code=200)
    return recover_structured_body(page, parse_generic(page))


def test_deadline_and_application_area_survive_even_when_only_visible_text_is_the_description():
    offer = mark(f"""
      <div itemscope itemprop="hiringOrganization" itemtype="https://schema.org/Organization">
        <span itemprop="name">East Campus</span>
      </div>
      {OFFICE}{REGION}
      <meta itemprop="datePosted" content="2019-10-25">
      <time itemprop="dateModified" datetime="2019-11-18"></time>
      {EXPIRED}
      <p itemprop="description">{TASKS}</p>
    """)
    job = parse(offer)
    assert job.company == "East Campus" and job.title == TITLE
    assert job.location == "Porto | PT | Canada"
    assert job.applicant_locations == "Canada"
    assert job.valid_through_expired and job.posting_date_verified
    assert job.posting_date == "2019-10-25" and job.updated_at == "2019-11-18"
    assert posting_status(PostingFetch(job=job)) == "closed"
    assert job._field_provenance["title"] == "microdata"


def test_repeated_application_requirements_are_not_office_addresses():
    offer = mark(REGION + REGION.replace("Canada", "Ireland") + OFFICE + OFFICE.replace("Porto", "Lisboa")
                 + '<meta itemprop="jobLocationType" content="TELECOMMUTE">')
    job = parse(offer)
    assert job.applicant_locations == "Canada | Ireland"
    assert "Porto" in job.location and "Lisboa" in job.location
    assert "Remote" in job.remote_text


def test_a_single_matching_description_can_supply_the_missing_body_and_verify_a_search_hit():
    offer = mark(f'<meta itemprop="description" content="&lt;p&gt;{TASKS}&lt;/p&gt;">')
    job = parse(offer, url=URL + "?utm_source=search")
    assert TASKS.strip() in job.body_text
    assert "&lt;" not in job.body_text and "<p>" not in job.body_text
    assert not job.apply_available
    assert confirms_employer_detail(job, TITLE)
    assert not confirms_employer_detail(job, "Another role")


def test_a_corroborated_requisition_does_not_need_a_separate_link():
    data = mark(
        '<span itemprop="identifier" itemscope itemtype="https://schema.org/PropertyValue">'
        '<data itemprop="value" value="39127"></data></span>' + REGION + EXPIRED, url=None)
    assert parse(data).valid_through_expired
    assert not parse(data.replace('value="39127"', 'value="65432"')).valid_through_expired


def test_jsonld_retains_priority_without_blending_two_versions_of_a_job():
    record = {"@type": "JobPosting", "title": "Original title", "url": URL,
              "applicantLocationRequirements": {"name": "Peru"}}
    original = f'<script type="application/ld+json">{json.dumps(record)}</script>'
    job = parse(original + mark(EXPIRED + REGION + OFFICE))
    assert job.title == "Original title" and job._field_provenance["title"] == "jsonld"
    assert not job.valid_through_expired and "Porto" not in job.location
    assert job.applicant_locations == "Peru"


@pytest.mark.parametrize("html", [
    mark(EXPIRED + REGION, url="/offers/19991"),
    mark(EXPIRED + REGION, url="https://elsewhere.example.org/offers/39127"),
    mark(EXPIRED + REGION, url="/offers/39127#other"),
    mark(EXPIRED + REGION, url="/offers/39127?req=another"),
    mark(EXPIRED + REGION, url="https://[bad"),
    mark(EXPIRED + REGION, url="#sidebar"),
    mark(EXPIRED + REGION, scope="hidden"),
    mark(EXPIRED + REGION, scope='itemref="unresolved"'),
    mark(EXPIRED + REGION).replace("schema.org", "not-schema.example"),
    mark(EXPIRED + REGION).replace("itemscope", ""),
    '<template>' + mark(EXPIRED + REGION) + '</template>',
    '<aside>' + mark(EXPIRED + REGION, url=None) + '</aside>',
    '<base href="https://elsewhere.example.org/">' + mark(EXPIRED + REGION),
    mark(EXPIRED + REGION) + mark("", title="Different role"),
    mark(EXPIRED + REGION, url=None) + mark("", title="Different role", url=None),
    mark(EXPIRED + REGION + '<link itemprop="url" href="/offers/11111">'),
    mark(EXPIRED + REGION + '<meta itemprop="title" content="Unrelated role">'),
    mark('<section itemscope itemtype="https://schema.org/Event">' + EXPIRED + REGION + '</section>'),
])
def test_foreign_nested_and_unbound_evidence_cannot_close_a_posting(html):
    job = parse(html)
    assert not job.valid_through_expired and not job.applicant_locations


def test_short_or_ambiguous_descriptions_do_not_replace_visible_evidence():
    assert "Hello" not in parse(mark('<meta itemprop="description" content="Hello">')).body_text
    fake = f'<meta itemprop="description" content="{TASKS}">'
    assert TASKS.strip() not in parse(mark(fake) + mark(fake)).body_text
    assert TASKS.strip() not in parse("Verify you are human" + mark(fake)).body_text
    assert TASKS.strip() not in parse(mark(fake + EXPIRED)).body_text
    assert not parse(mark(EXPIRED, url=None), url=HOST + "/jobs/").valid_through_expired
