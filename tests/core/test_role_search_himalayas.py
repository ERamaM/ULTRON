"""Himalayas role-search rows: the full description keeps its lines and says whether it is the full text."""

from __future__ import annotations

from ultron.core.feeds.role_search import SOURCES

HIMALAYAS = next(source for source in SOURCES if source.name == "himalayas")
JOB = {"title": "Analyst", "companyName": "Acme", "applicationLink": "https://himalayas.app/companies/acme/jobs/a",
       "guid": "https://himalayas.app/companies/acme/jobs/a", "excerpt": "A short teaser."}


def test_a_full_description_keeps_one_line_per_block_and_is_marked_full():
    job = {**JOB, "description": "<p>About  us</p><ul><li>German required</li><li>Excel</li></ul>"}
    [row] = HIMALAYAS.parse({"jobs": [job]})
    assert row["description"] == "About us\nGerman required\nExcel"
    assert row["full_description"] is True


def test_an_excerpt_only_job_is_not_marked_full():
    [row] = HIMALAYAS.parse({"jobs": [{**JOB, "description": ""}]})
    assert row["description"] == "A short teaser." and row["full_description"] is False
