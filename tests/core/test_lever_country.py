"""Lever states the country of a bare "Remote" US posting (see test_finalize_scope for what a European profile does with it)."""

from __future__ import annotations

from ultron.core.ats.clients import lever


class _Client:
    def __init__(self, payload):
        self.payload = payload

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        return self.payload


def _posting(location: str, country: str | None) -> dict:
    return {"text": "Financial Controller", "hostedUrl": f"https://jobs.lever.co/acme/{location}-{country}",
            "categories": {"location": location}, "country": country, "workplaceType": "remote"}


def test_a_bare_remote_us_posting_names_the_united_states():
    payload = [_posting("Remote", "US"), _posting("Remote", None), _posting("Remote", "DE"), _posting("Austin, TX", "US")]
    locations = [job.location for job in lever.fetch_lever_jobs("acme", client=_Client(payload))]
    assert locations == ["Remote, United States", "Remote", "Remote", "Austin, TX"]

