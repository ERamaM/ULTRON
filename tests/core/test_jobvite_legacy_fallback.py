"""Jobvite's legacy fallback never invents postings from unrelated links (audit finding)."""

from __future__ import annotations

from ultron.core.ats.clients.jobvite import fetch_jobvite_jobs

_EMPTY_CURRENT_SITE = """
<html><head><style>.jv-job-list .jv-job-list-name { padding: 0 }</style></head>
<body><div class="jv-page-body"><p class="jv-no-jobs">There are no open jobs</p></div>
<footer><a href="/acme/search" title="Search jobs">Search</a></footer></body></html>
"""


class _Page:
    def __init__(self, html: str):
        self.html = html

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        raise AssertionError(url)

    def request_text(self, url, timeout=None):
        return self.html


def test_empty_board_with_inline_style_and_footer_link_has_no_postings():
    assert fetch_jobvite_jobs("acme", client=_Page(_EMPTY_CURRENT_SITE)) == []


def test_legacy_anchor_keeps_title_href_and_location_from_one_tag():
    html = ('<div class="jv-job-list"><a title="Other" href="/acme/about">About</a>'
            '<a href="/acme/job/o1" data-title="Engineer" data-location="Madrid">Engineer</a></div>')
    jobs = fetch_jobvite_jobs("acme", client=_Page(html))
    assert [(j.title, j.apply_url, j.location) for j in jobs] == [
        ("Engineer", "https://jobs.jobvite.com/acme/job/o1", "Madrid")]
