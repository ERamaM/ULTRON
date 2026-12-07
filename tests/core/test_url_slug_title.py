"""A careers page whose page title is a slogan: the line its URL path spells is the posting title (campaign C25)."""

from __future__ import annotations

import pytest

from ultron.core.extractors.base import parse_generic
from ultron.core.extractors.page_title import url_slug_title_line
from ultron.core.models import JobRawPage

URL = "https://career.example.com/job/ExampleAcademyJuniorJavaDeveloperMadrid/79133"
PAGE = """<html><head><title>Join now our Example team</title>
<meta property="og:title" content="Join now our Example team"></head><body>
<p>BUILD THE FUTURE WITH US</p><h2>Example Academy - Junior Java Developer - Madrid</h2><p>Apply</p>
<p>Madrid, Spain</p><p>We seek a Junior Java Developer who shares our passion.</p></body></html>"""


def test_the_line_the_url_spells_replaces_a_slogan_title():
    job = parse_generic(JobRawPage(url=URL, final_url=URL, status_code=200, html=PAGE))
    assert job.title == "Example Academy - Junior Java Developer - Madrid"


def test_a_page_whose_url_spells_no_line_keeps_its_title():
    url = "https://career.example.com/job/79133"
    job = parse_generic(JobRawPage(url=url, final_url=url, status_code=200, html=PAGE))
    assert job.title == "Join now our Example team"


@pytest.mark.parametrize(("url", "lines", "expected"), [
    (URL, ["Apply", "Example Academy - Junior Java Developer - Madrid"], "Example Academy - Junior Java Developer - Madrid"),
    ("https://x.example/jobs/junior-java-developer-madrid?ref=1", ["Junior Java Developer (Madrid)"],
     "Junior Java Developer (Madrid)"),
    ("https://x.example/jobs/1234567890123", ["1234567890123"], ""),  # a numeric id spells no title
    ("https://x.example/jobs/short", ["short"], ""),
    (URL, ["Something else"], ""),
    # Codex review of #211: an ancestor section a breadcrumb repeats is not the posting title.
    ("https://x.example/software-engineering/junior-java-developer/12345",
     ["Software Engineering", "Junior Java Developer"], "Junior Java Developer"),
    ("https://x.example/software-engineering/12345", ["Software Engineering"], "Software Engineering"),
])
def test_url_slug_title_line(url, lines, expected):
    assert url_slug_title_line(url, lines) == expected
