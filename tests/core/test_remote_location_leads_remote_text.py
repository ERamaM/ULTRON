"""An explicitly remote location leads the remote text when the chosen remote line names no remote work."""

from __future__ import annotations

import pytest

from ultron.core.extractors import base
from ultron.core.models import JobRawPage
from ultron.core.rules.hard_filters import is_full_remote_only


@pytest.mark.parametrize(("location", "remote_text", "expected"), [
    ("Remote role Latvia; Remote role United Kingdom", "Current job openings (we're hiring remotely)", True),
    ("Remote role Latvia", "Remote", False),  # the remote text already names remote work
    ("Madrid", "we are hiring remotely", False),  # the location names no workplace
])
def test_location_names_remote_work(location, remote_text, expected):
    assert base.location_names_remote_work(location, remote_text) is expected


# Live (campaign E13): Lokalise's "Remote role ..." Senior Account Manager was discarded as hybrid because the
# remote text was the board header "Current job openings (we're hiring remotely)".
def test_a_remote_role_location_beats_a_board_header():
    html = """<html><head><script type="application/ld+json">
    {"@type": "JobPosting", "title": "Senior Account Manager", "hiringOrganization": {"name": "Lokalise"},
     "jobLocation": {"address": {"addressLocality": "Remote role Latvia; Remote role United Kingdom"}}}
    </script></head><body><p>Current job openings (we're hiring remotely)</p><h1>Senior Account Manager</h1>
    <p>Own a portfolio of enterprise customers.</p></body></html>"""
    url = "https://boards.greenhouse.io/lokalise/jobs/1"
    job = base.parse_generic(JobRawPage(url=url, final_url=url, status_code=200, html=html))
    assert job.remote_text.startswith("Remote role Latvia")
    assert is_full_remote_only(job.remote_text, job.body_text)
