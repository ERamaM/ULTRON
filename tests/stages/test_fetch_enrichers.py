"""API enrichers must survive malformed vendor JSON and leave the job unchanged."""

from __future__ import annotations

import json

import pytest

from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.stages.fetch import _bamboohr_api_enrich, _extract_page


class FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls: list[str] = []

    def request_json(self, url, **kwargs):
        self.calls.append(url)
        return self.payload


def _bamboo_case():
    url = "https://acme.bamboohr.com/careers/42"
    candidate = CandidateUrl(query_id="bamboohr:acme", query="", source_url=url, normalized_url=url,
                             domain="acme.bamboohr.com", source_type="ats_api", source_key="bamboohr:acme")
    job = ExtractedJob(apply_url=url, domain="acme.bamboohr.com", title="ML Engineer", body_text="short")
    return candidate, job


@pytest.mark.parametrize("payload", [{"result": ["unexpected"]}, {"result": "unexpected"}])
def test_bamboohr_malformed_payload_leaves_job_unchanged(payload):
    candidate, job = _bamboo_case()
    client = FakeClient(payload)
    assert _bamboohr_api_enrich(candidate, job, client) == (job, False)
    assert client.calls


def test_bamboohr_well_formed_payload_still_enriches():
    candidate, job = _bamboo_case()
    payload = {"result": {"jobOpening": {"jobOpeningName": "Senior ML Engineer",
                                         "description": "<p>" + "Build ranking models. " * 5 + "</p>"}}}
    enriched, used = _bamboohr_api_enrich(candidate, job, FakeClient(payload))
    assert used and enriched.title == "Senior ML Engineer"


@pytest.mark.parametrize("answer", [True, False])
def test_vendor_detail_keeps_priority_over_long_structured_description(answer):
    candidate, _ = _bamboo_case()
    opening = {"jobOpeningName": "Field Educator", "locationType": "0", "description": "Deliver classes in person."}
    client = FakeClient({"result": {"jobOpening": opening}} if answer else {})
    node = {"@type": "JobPosting", "title": "Field Educator", "url": candidate.normalized_url,
            "description": "Coordinate remote training. " * 60}
    html = f'<script type="application/ld+json">{json.dumps(node)}</script>'
    result = _extract_page(candidate, client, ["bamboohr.com"], (200, candidate.normalized_url, html))
    assert len(client.calls) == 1
    assert result.job
    if answer:
        assert "On-site" in result.job.remote_text
        assert result.job.body_text == "Deliver classes in person."
    else:
        assert "Coordinate remote training" in result.job.body_text


@pytest.mark.parametrize("suffix", ["?utm_source=news", "/application"])
def test_a_vendor_url_alias_can_still_prove_a_closure(suffix):
    from ultron.stages.fetch import posting_status

    job_id = "400eae9d-dbed-4266-aa91-97aa0883e330"
    url = f"https://jobs.ashbyhq.com/Example/{job_id}"
    row = CandidateUrl(query_id="web:1", query="", source_url=url, normalized_url=url,
                       domain="jobs.ashbyhq.com", source_type="web_search", source_key="web_search")
    node = {"@type": "JobPosting", "title": "Field Educator",
            "url": f"https://jobs.ashbyhq.com/example/{job_id}{suffix}",
            "description": "This job is no longer available."}
    html = f'<script type="application/ld+json">{json.dumps(node)}</script>'
    result = _extract_page(row, FakeClient({}), [], (200, url, html))
    assert posting_status(result) == "closed"


@pytest.mark.parametrize("placeholder", ["", "You need to enable JavaScript to run this app."])
def test_an_empty_ambiguous_posting_with_a_vendor_fingerprint_is_unusable(placeholder):
    candidate, _ = _bamboo_case()
    node = {"@type": "JobPosting", "title": "Field Educator", "url": candidate.normalized_url,
            "description": "Coordinate remote training. " * 60}
    html = f'<script type="application/ld+json">{json.dumps([node, node])}</script>{placeholder}'
    result = _extract_page(candidate, FakeClient({}), [], (200, candidate.normalized_url, html))
    assert result.job is None and result.error["error"] == "js_shell"
