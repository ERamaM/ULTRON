"""API enrichers must survive malformed vendor JSON and leave the job unchanged."""

from __future__ import annotations

import pytest

from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.stages.fetch import _bamboohr_api_enrich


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
