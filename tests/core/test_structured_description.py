"""An employer's structured description can supply the missing body of a script-rendered vacancy."""

from __future__ import annotations

import json

import pytest

from ultron.core.extractors.base import parse_generic, recover_structured_body
from ultron.core.models import JobRawPage

_URL = "https://careers.example.org/jobs/88271"
_DUTIES = (
    "Coordinate the mobile team and plan community outreach. "
    "Run weekly workshops, mentor apprentices and document progress in the field. "
    "Candidates must be based in Nairobi. "
)
_JOB = {
    "@type": "JobPosting",
    "url": "/jobs/88271",
    "title": "Field Educator",
    "hiringOrganization": {"name": "Example Learning"},
    "jobLocation": {"address": {"addressLocality": "Nairobi", "addressCountry": "KE"}},
    "description": f"<p>{_DUTIES}</p><p><strong>English</strong> required.</p><script>hidden</script>",
}


def _parse(*nodes: dict, visible: str = "", url: str = _URL):
    data = json.dumps({"@graph": nodes}).replace("</", "<\\/")
    html = f'<script type="application/ld+json">{data}</script>{visible}'
    page = JobRawPage(url=url, final_url=url, html=html, status_code=200)
    return recover_structured_body(page, parse_generic(page))


def test_exact_vacancy_description_survives_a_sibling_and_does_not_invent_apply_evidence():
    other = dict(_JOB, url="/jobs/12345", description="Other vacancy. " * 22)
    job = _parse(other, dict(_JOB, description=_JOB["description"] + " Apply now."), url=_URL + "?utm_source=web")
    assert _DUTIES.strip() in job.body_text
    assert "English required." in job.body_text
    assert "Other vacancy" not in job.body_text and "hidden" not in job.body_text
    assert job.apply_available is False
    assert job.apply_url == _URL + "?utm_source=web"
    assert job.title == "Field Educator"
    assert "Nairobi" in job.location


@pytest.mark.parametrize("visible", ["<title>Field Educator</title>", "Enable JavaScript", "<h1>Field Educator</h1>"])
def test_sparse_visible_evidence_is_retained(visible):
    job = _parse(_JOB, visible=visible + "<p>Apply now</p>")
    assert _DUTIES.strip() in job.body_text
    assert "Apply now" in job.body_text and job.apply_available


@pytest.mark.parametrize("identifier", [88271, "88271", {"@type": "PropertyValue", "value": "88271"}])
def test_one_url_less_posting_can_corroborate_its_requisition(identifier):
    node = {k: v for k, v in _JOB.items() if k != "url"}
    job = _parse(dict(node, identifier=identifier))
    assert _DUTIES.strip() in job.body_text


@pytest.mark.parametrize(
    "fields",
    [
        {"url": None}, {"url": "", "identifier": "8271"}, {"url": "#other"}, {"url": "/jobs/77182"},
        {"url": "/jobs/88271?id=2"}, {"url": "https://foreign.example/jobs/88271"},
        {"url": "/jobs/77182", "identifier": "88271"}, {"url": "https://["}, {"url": "x" * 10000},
        {"url": None, "identifier": {"value": ["88271"]}}, {"title": ""}, {"description": 42},
        {"description": "Work with us."}, {"description": "<div></div>" * 100},
    ],
)
def test_insufficient_evidence_cannot_turn_a_shell_into_a_readable_vacancy(fields):
    assert not _parse(dict(_JOB, **fields)).body_text


def test_several_url_less_jobs_are_not_an_individual_page():
    anonymous = dict(_JOB, url=None, identifier="88271")
    assert not _parse(anonymous, dict(anonymous, identifier="77182")).body_text


@pytest.mark.parametrize("url", ["https://careers.example.org/", "https://careers.example.org/jobs"])
def test_root_and_board_pages_are_not_requisitions(url):
    assert not _parse(dict(_JOB, url=url), url=url).body_text


def test_same_path_different_requisition_in_query_is_not_the_posting():
    url = "https://careers.example.org/opening?req=123"
    assert not _parse(dict(_JOB, url="?req=432"), url=url).body_text
    assert _DUTIES.strip() in _parse(dict(_JOB, url=url), url=url).body_text


def test_visible_body_wins_over_stale_structured_copy():
    text = "Local residents only. " * 12
    assert _parse(_JOB, visible=text).body_text == text.strip()


def test_expiry_and_closure_are_preserved():
    expired = _parse(dict(_JOB, validThrough="2001-01-01"))
    assert expired.valid_through_expired
    closed = _parse(_JOB, visible="This job is no longer available.")
    assert not closed.is_open_hint and _DUTIES.strip() not in closed.body_text
    notice = _parse(dict(_JOB, description=f"<p>This job is no longer available.</p>{_DUTIES}"))
    assert not notice.is_open_hint


def test_large_description_respects_the_posting_limit():
    assert len(_parse(dict(_JOB, description="A" * 30000)).body_text) == 30000
    assert not _parse(dict(_JOB, description=_DUTIES * 400)).body_text


@pytest.mark.parametrize("route", ["/open-positions", "/jobs?page=2", "/job-search?page=2"])
def test_listing_links_do_not_identify_individual_postings(route):
    page_url = f"https://careers.example.org{route}"
    assert not _parse(dict(_JOB, url=route), url=page_url).body_text
    first = dict(_JOB, url=route + "#job1")
    second = dict(_JOB, title="Field Officer", url=route + "#job2")
    assert not _parse(first, second, url=page_url).body_text


def test_two_postings_with_the_same_url_are_ambiguous():
    assert not _parse(_JOB, dict(_JOB, title="Unrelated Vacancy")).body_text


def test_posted_label_in_a_verified_description_is_evidence_but_a_deadline_is_not():
    job = _parse(dict(_JOB, description=f"<p>Date posted: 2020-05-01</p>{_DUTIES}"))
    assert job.posting_date_verified and job.posting_date == "2020-05-01"
    dated = _parse(dict(_JOB, datePosted="2020-04-04", description=f"<p>Date posted: 2020-05-01</p>{_DUTIES}"))
    assert dated.posting_date == "2020-04-04"
    deadline = _parse(dict(_JOB, description=f"<p>Closing date: 2030-05-01</p>{_DUTIES}"))
    assert not deadline.posting_date_verified


def test_long_text_must_not_lose_a_final_closure():
    job = _parse(dict(_JOB, description=_DUTIES * 400 + "This job is no longer available."))
    assert not job.body_text  # The shell remains unusable, never an apparently open truncated vacancy.


def test_a_matching_title_slug_can_identify_a_vacancy_without_a_number():
    url = "https://careers.example.org/jobs/community-field-educator"
    node = dict(_JOB, title="Community Field Educator", url=url)
    assert _DUTIES.strip() in _parse(node, url=url).body_text
    assert not _parse(dict(node, title="Field Educator"), url=url).body_text


def test_a_slug_corroborates_a_single_unlinked_title_but_not_a_recommendation():
    url = "https://careers.example.org/jobs/community-field-educator"
    node = dict(_JOB, title="Community Field Educator", url=None)
    assert _DUTIES.strip() in _parse(node, url=url).body_text
    assert not _parse(node, _JOB, url=url).body_text


def test_a_conflicting_requisition_in_the_page_query_cannot_confirm_anonymous_data():
    assert not _parse(dict(_JOB, url=None, identifier="88271"), url=_URL + "?jobid=78239").body_text


def test_overloaded_metadata_does_not_promote_a_list_to_a_posting():
    other = dict(_JOB, url="/jobs/12345")
    assert not _parse(_JOB, *([other] * 50)).body_text


def test_mismatched_page_and_selected_title_do_not_combine():
    data = json.dumps(dict(_JOB, description=_DUTIES))
    page = JobRawPage(url=_URL, final_url=_URL, status_code=200,
                      html=f'<script type="application/ld+json">{data}</script>')
    job = parse_generic(page).model_copy(update={"title": "Field Officer"})
    assert recover_structured_body(page, job) is job


@pytest.mark.parametrize("url", [_URL + "#related", _URL + "?q=" + "a" * 2048])
def test_unreliable_page_identity_has_no_verified_body(url):
    assert not _parse(dict(_JOB, url=url), url=url).body_text


@pytest.mark.parametrize(
    ("url", "other"),
    [
        (_URL, _URL + "#other"),
        ("https://job-boards.greenhouse.io/acme/jobs/88271", "https://boards.greenhouse.io/acme/jobs/88271"),
    ],
)
def test_a_description_cannot_borrow_the_deadline_of_another_node_with_the_same_identity(url, other):
    alias = dict(_JOB, url=other, validThrough="2999-01-01", applicantLocationRequirements={"name": "Spain"})
    closed = dict(_JOB, url=url, validThrough="2001-01-01")
    assert not _parse(alias, closed, url=url).body_text


def test_a_short_or_invalid_identifier_does_not_corroborate_a_vacancy():
    for value in (71, "abcd"):
        assert not _parse(dict(_JOB, url=None, identifier=value)).body_text


def test_an_invalid_page_cannot_supply_a_verified_description():
    from bs4 import BeautifulSoup

    from ultron.core.extractors.jsonld import verified_description

    assert not verified_description(BeautifulSoup("", "html.parser"), "file:///jobs/88271", "Field Educator")


def test_a_mismatched_requisition_overrules_a_matching_slug():
    url = "https://careers.example.org/jobs/community-field-educator/88271"
    node = dict(_JOB, title="Community Field Educator", url=None, identifier="77182")
    assert not _parse(node, url=url).body_text
