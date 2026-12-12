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


def test_a_related_job_with_the_same_title_does_not_close_the_page():
    other = (
        '<h1>Software Engineer</h1><p>Location: Madrid, Spain</p><p>Apply now</p>'
        '<section><h2>Related roles</h2>'
        '<article itemscope itemtype="https://schema.org/JobPosting">'
        '<a href="/jobs/software-engineer/88222"><span itemprop="title">Software Engineer</span></a>'
        + EXPIRED + REGION + '</article></section>'
    )
    job = parse(other, HOST + "/jobs/software-engineer/39127")
    assert not job.valid_through_expired and not job.applicant_locations


def test_a_missing_description_is_not_expanded_by_repeating_visible_text():
    from ultron.core.extractors import ashby
    from ultron.stages.fetch import unusable_page_reason

    sentence = "Build reports for our sales team. Applicants must live in Canada."
    html = mark(f'<p itemprop="description">{sentence}</p>') + '<script src="/app.js"></script>'
    page = JobRawPage(url=URL, final_url=URL, html=html, status_code=200)
    job = ashby.parse(page)
    assert job.body_text.count(sentence) == 1
    assert unusable_page_reason(html, job) == "js_shell"


def test_an_unrelated_organization_does_not_block_recovery_from_the_correct_board():
    from ultron.core.extractors.jsonld import matches_empty_board_posting

    org = '<div itemscope itemtype="https://schema.org/Organization"><meta itemprop="name" content="School"></div>'
    assert matches_empty_board_posting(org, URL, TITLE, "School")
    assert not matches_empty_board_posting(mark(EXPIRED, url="/offers/13337"), URL, TITLE, "School")
    assert not matches_empty_board_posting(mark("") + mark(""), URL, TITLE, "School")


def test_two_serializations_of_the_same_vacancy_preserve_deadlines_and_applicant_limits():
    record = {"@type": "JobPosting", "title": TITLE, "url": URL, "validThrough": "2099-12-31",
              "hiringOrganization": {"@type": "Organization", "name": "North School"}}
    original = f'<script type="application/ld+json">{json.dumps(record)}</script>'
    extra = '<meta itemprop="hiringOrganization" content="North School">' + REGION
    job = parse(original + mark(extra + EXPIRED))
    assert job._field_provenance["title"] == "jsonld"
    assert job.valid_through_expired and job.applicant_locations == "Canada"
    current = parse(original + mark(extra))
    assert current.applicant_locations == "Canada" and not current.valid_through_expired
    different = parse(original + mark(extra.replace("North School", "West School") + EXPIRED))
    assert not different.valid_through_expired and not different.applicant_locations


def test_a_repeated_unlinked_title_in_a_list_has_no_identity():
    job = parse(mark(EXPIRED + REGION, url=None).replace("h1", "h3"), HOST + "/offers/community-programme-coordinator")
    assert not job.valid_through_expired and not job.applicant_locations


@pytest.mark.parametrize(("path", "target"), [
    ("file:///offers/39127", "/offers/39127"),
    (HOST + "/openings/", "/openings/"),
    (HOST + "/offers/39127#other", "/offers/39127"),
])
def test_generic_or_invalid_pages_do_not_supply_vacancy_evidence(path, target):
    assert not parse(mark(EXPIRED, url=target), path).valid_through_expired


def test_a_distinct_global_item_identifier_is_not_a_job_link():
    data = mark(EXPIRED, url=None, scope='itemid="https://careers.example.org/jobs/84562"')
    assert not parse(data, HOST + "/offers/community-programme-coordinator").valid_through_expired


def test_a_nested_country_and_inline_heading_preserve_the_actual_work_location():
    location = OFFICE.replace(
        '<meta itemprop="addressCountry" content="PT">',
        '<span itemprop="addressCountry" itemscope itemtype="https://schema.org/Country">'
        '<span itemprop="name">Portugal</span></span>',
    )
    job = parse(mark(location, url=None), HOST + "/offers/community-programme-coordinator")
    assert job.location == "Porto | Portugal"


def test_repeated_descriptions_retain_new_restrictions():
    text = "Work remotely with service customers."
    data = mark(f'<p>{text}</p><meta itemprop="description" content="{text} {TASKS} Residents of Kenya only.">')
    assert "Residents of Kenya only." in parse(data).body_text
