"""Postings whose URLs end in one job id on one host under different slugs take one evaluation slot (ab-mat1)."""

from __future__ import annotations

from ultron.stages.filter import SAME_JOB_URL_REASON, classify_postings
from ultron.stages.posting_copies import same_job_url_copies

HOST = "https://careers.example-employer.test"


def _row(url: str, *, source_type: str, found_at: str = "", location: str = "Porvoo, Finland") -> dict:
    return {"identity_key": f"url://{(found_at or url).split('://', 1)[1]}",
            "candidate": {"source_type": source_type, "normalized_url": found_at or url},
            "job": {"company": "Example Employer", "title": "Materials Engineer", "apply_url": url,
                    "location": location}}


BOARD = _row(f"{HOST}/jobs/8773918-materials-engineer-materiaali-insinoori", source_type="ats_api")
WEB = _row(f"{HOST}/jobs/8773918-materials-engineer", source_type="web_search", location="Porvoo | Finland | FI")


def test_a_web_find_with_another_slug_of_the_same_job_id_is_the_board_postings_copy():
    assert same_job_url_copies([WEB, BOARD]) == {0: BOARD["identity_key"]}
    # The URL the find was found at counts too, when the fetched page redirected elsewhere.
    redirected = _row(f"{HOST}/somewhere", source_type="web_search", found_at=f"{HOST}/jobs/8773918-other-slug")
    assert same_job_url_copies([BOARD, redirected]) == {1: BOARD["identity_key"]}


def test_without_a_board_posting_the_first_listed_find_is_the_original():
    other = _row(f"{HOST}/jobs/8773918-materiaali-insinoori", source_type="web_search")
    assert same_job_url_copies([WEB, other]) == {1: WEB["identity_key"]}
    assert same_job_url_copies([WEB, other], skip={0}) == {}


def test_other_ids_hosts_locations_aggregators_and_ambiguous_slugs_are_kept():
    rows = [
        BOARD,
        _row(f"{HOST}/jobs/8773919-materials-engineer", source_type="web_search"),  # another id
        _row("https://careers.other-employer.test/jobs/8773918-x", source_type="web_search"),  # another host
        _row(f"{HOST}/jobs/Madrid/8773918-materials-engineer", source_type="web_search"),  # a per-location copy
        _row("https://www.indeed.com/jobs/8773918-materials-engineer", source_type="web_search"),  # an aggregator
        _row(f"{HOST}/jobs/8773918-2026-12345", source_type="web_search"),  # two ids in the slug
        _row(f"{HOST}/jobs/2026-materials-engineer", source_type="web_search"),  # a year is no job id
        _row(f"{HOST}/jobs/materials-engineer-28001", source_type="web_search"),  # a trailing postcode
        _row(f"{HOST}/jobs/process-engineer-28001", source_type="web_search"),
    ]
    assert same_job_url_copies(rows) == {}
    broken = {**WEB, "job": {**WEB["job"], "apply_url": "http://[broken/jobs/8773918-x"}, "candidate": {}}
    assert same_job_url_copies([broken, BOARD]) == {}


def test_classify_drops_the_copy_before_evaluation_and_evaluates_the_board_posting():
    rows = []
    for row in (WEB, BOARD):
        job = {**row["job"], "domain": "careers.example-employer.test", "remote_text": "Hybrid",
               "body_text": "Develop polymer materials for our products. Hybrid work in Porvoo.",
               "apply_available": True}
        rows.append({**row, "job": job})
    profile = {"criteria": {"role_focus_terms": ["materials engineer"], "remote_policy": {"required": "any"}}}
    _kept, _ambiguous, discarded, reasons = classify_postings(rows, profile, 50)
    copies = [row for row in discarded if row["reason"] == SAME_JOB_URL_REASON]
    assert [row["identity_key"] for row in copies] == [WEB["identity_key"]]
    assert copies[0]["detail"] == f"copy of {BOARD['identity_key']}"
    assert reasons[SAME_JOB_URL_REASON] == 1
    assert all(row.get("identity_key") != BOARD["identity_key"] for row in discarded)
