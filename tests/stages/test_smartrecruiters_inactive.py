"""A SmartRecruiters posting the API marks inactive is read as closed (campaign E15, a Wise row)."""

from __future__ import annotations

import pytest

from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.stages.fetch import _smartrecruiters_api_lookup

URL = "https://jobs.smartrecruiters.com/Wise/744000012345678-software-engineer"


class _Client:
    def __init__(self, payload):
        self.payload = payload

    def request_json(self, url, allowed_domains=()):
        return self.payload


@pytest.mark.parametrize(("active", "expired"), [(False, True), (True, False), (None, False)])
def test_inactive_posting_is_expired(active, expired):
    payload = {"name": "Software Engineer", "company": {"name": "Wise"}, "location": {"city": "Madrid"},
               "jobAd": {"sections": {"jobDescription": {"text": "<p>Build payments.</p>"}}}}
    if active is not None:
        payload["active"] = active
    candidate = CandidateUrl(query_id="smartrecruiters:Wise", query="", source_url=URL, normalized_url=URL,
                             domain="jobs.smartrecruiters.com", source_type="ats_api",
                             source_key="smartrecruiters:Wise")
    job = ExtractedJob(apply_url=URL, domain="jobs.smartrecruiters.com", title="", body_text="")
    enriched, ok, described = _smartrecruiters_api_lookup(candidate, job, _Client(payload))
    assert ok and described
    assert enriched.valid_through_expired is expired
