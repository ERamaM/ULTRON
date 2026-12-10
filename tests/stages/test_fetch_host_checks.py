"""Vendor host checks must compare parsed hostnames, not substrings of the URL."""

from __future__ import annotations

from ultron.core.models import CandidateUrl
from ultron.stages.fetch import _greenhouse_api_fallback


class RecordingClient:
    def __init__(self):
        self.calls: list[str] = []

    def request_json(self, url, **kwargs):
        self.calls.append(url)
        return {}


def _candidate(url: str, source_key: str = "") -> CandidateUrl:
    return CandidateUrl(query_id="q", query="", source_url=url, normalized_url=url, domain="", source_type="web",
                        source_key=source_key)


def test_greenhouse_fallback_reads_every_board_from_the_main_api_host():
    client = RecordingClient()
    lookalike = "https://jobs.eu.greenhouse.io.example.com/careers?gh_jid=123"
    _greenhouse_api_fallback(_candidate(lookalike, "greenhouse:acme"), client)
    assert client.calls and client.calls[0].startswith("https://boards-api.greenhouse.io/")

    client = RecordingClient()
    _greenhouse_api_fallback(_candidate("https://job-boards.eu.greenhouse.io/acme/jobs/123"), client)
    # boards-api.eu.greenhouse.io does not resolve: the main API host serves EU boards' jobs too.
    assert client.calls == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"]
