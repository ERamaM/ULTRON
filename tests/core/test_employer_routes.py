from __future__ import annotations

import pytest

from ultron.core.discovery.employer_routes import confirms_employer_detail, possible_employer_detail, requisition_detail
from ultron.core.models import ExtractedJob
from ultron.core.web_search.models import SearchHit

HOST = "https://studio.example.org"
TITLE = "Mechanical Design Engineer"


def _hit(path, title=TITLE, snippet="", query=TITLE):
    return SearchHit(title, HOST + path, snippet, query, "searxng")


@pytest.mark.parametrize(("path", "expected"), [
    ("/?gh_jid=12475", True), ("/?job_id=FX345", True), ("/?rid=839485", False),
    ("/?wdi=32542", False), ("/?postingID=452807", True), ("/?ashby_jid=ff25112a-b275-4421", True),
    ("/?gh_jid=452&alias=0", False), ("/?job_id=marketing", False), ("/?id=4445", False),
])
def test_requisition_is_one_specific_identifier(path, expected):
    assert requisition_detail(HOST + path) is expected


def test_a_number_and_a_topic_are_not_evidence_of_a_job():
    assert not possible_employer_detail(_hit("/learning/12345"))
    assert not possible_employer_detail(_hit("/learning/2027", snippet="Apply now"))
    assert not possible_employer_detail(_hit("/programme/operations-manager-2025", "Operations Manager"))
    assert not possible_employer_detail(_hit("/team/automotive-design-engineer-9876"))
    assert not possible_employer_detail(_hit("/" + "a" * 2048 + "/vacantes/7654"))
    assert not possible_employer_detail(_hit("/emplois/2356", "…"))
    assert not possible_employer_detail(_hit("/en/DE-4256", query="Unrelated topic"))


def test_slug_and_text_have_independent_support():
    assert possible_employer_detail(_hit("/centre/mechanical-design-engineer", snippet="Apply now"))
    assert possible_employer_detail(_hit("/centre/mechanical-design-engineer-m-w-d", TITLE + " (m/w/d)"))
    assert possible_employer_detail(_hit("/centre/DE-4256"))
    assert possible_employer_detail(_hit("/centre/3261-TA239"))
    assert possible_employer_detail(_hit("/offres-emploi/7654.html", query="Other wording"))
    assert possible_employer_detail(_hit("/centre/technicienne-qualite-48103", "Technicienne qualité"))
    assert not possible_employer_detail(_hit("/centre/mechanical-design-engineer"))


@pytest.mark.parametrize("evidence", [
    {"apply_available": True, "body_text": "Apply now"}, {"provenance": "jsonld"},
    {"body_text": "Jetzt bewerben"},
])
def test_detail_needs_title_and_job_evidence(evidence):
    job = ExtractedJob(title=TITLE, apply_url=HOST + "/a", domain="studio.example.org", **evidence)
    if "provenance" in evidence:
        job._field_provenance["title"] = evidence["provenance"]
    assert confirms_employer_detail(job, TITLE + " | Studio")
    assert not confirms_employer_detail(job, "Mechanical CAD Engineer")
    assert not confirms_employer_detail(job, "Open positions")


def test_a_date_on_its_own_does_not_confirm_a_job():
    job = ExtractedJob(title=TITLE, apply_url=HOST + "/a", domain="studio.example.org", posting_date_verified=True)
    assert not confirms_employer_detail(job, TITLE)


@pytest.mark.parametrize(("actual", "expected"), [
    ("Senior ML Engineer Recruiter", "Senior ML Engineer"),
    ("Senior Engineer", "Senior ML Engineer"),
    ("Engineer", "Chemical Engineer"),
    ("Accountant", "Assistant Accountant"),
])
def test_title_terms_cannot_drop_or_add_a_role(actual, expected):
    job = ExtractedJob(title=actual, apply_url=HOST + "/a", domain="studio.example.org",
                       apply_available=True, body_text="Apply now")
    assert not confirms_employer_detail(job, expected)


def test_localized_single_word_title_can_have_an_employer_suffix():
    job = ExtractedJob(title="Abogado", apply_url=HOST + "/a", domain="studio.example.org",
                       apply_available=True, company="Studio", body_text="Apply now")
    assert confirms_employer_detail(job, "Abogado | Studio")


@pytest.mark.parametrize("content", ["Terms and conditions apply.", "City news about a local award."])
def test_incidental_apply_or_location_and_date_do_not_qualify(content):
    job = ExtractedJob(title=TITLE, apply_url=HOST + "/a", domain="studio.example.org",
                       apply_available="apply" in content, location="City", posting_date_verified=True, body_text=content)
    assert not confirms_employer_detail(job, TITLE)
