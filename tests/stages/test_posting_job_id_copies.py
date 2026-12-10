"""A web find whose URL carries the job id of the employer's board posting takes no evaluation slot (ab-fin5 x3)."""

from __future__ import annotations

from ultron.stages.filter import EMPLOYER_COPY_REASON, classify_postings
from ultron.stages.posting_copies import same_job_id_copies


def _board(identity: str, url: str, *, company: str = "Canonical", title: str = "Revenue Accounting Manager") -> dict:
    vendor, board, _job = identity.split(":", 2)
    return {"identity_key": identity, "candidate": {"source_type": "ats_api", "source_key": f"{vendor}:{board}"},
            "job": {"company": company, "title": title, "apply_url": url, "location": "Home based - EMEA"}}


def _web(url: str, *, company: str = "Canonical", title: str = "Revenue Accounting Manager",
         source_type: str = "web_search") -> dict:
    return {"identity_key": f"url://{url.split('://', 1)[1]}", "candidate": {"source_type": source_type},
            "job": {"company": company, "title": title, "apply_url": url, "location": "Location:"}}


BOARD = _board("greenhouse:canonical:5830044", "https://job-boards.greenhouse.io/canonical/jobs/5830044")
WEB = _web("https://canonical.com/careers/5830044/revenue-accounting-manager-remote")


def test_a_web_find_with_the_board_posting_id_of_the_same_employer_is_its_copy():
    assert same_job_id_copies([WEB, BOARD]) == {0: "greenhouse:canonical:5830044"}


def test_the_employer_is_matched_by_the_web_host_when_the_names_differ():
    web = _web("https://canonical.com/careers/5830044/revenue-accounting-manager-remote", company="Canonical Ltd.")
    other = _web("https://canonical.com/careers/5830044/x", company="Ubuntu by Canonical")
    assert same_job_id_copies([web, other, BOARD]) == {0: "greenhouse:canonical:5830044",
                                                       1: "greenhouse:canonical:5830044"}


def test_another_employer_another_id_short_numbers_and_board_pairs_are_kept():
    rows = [
        BOARD,
        _web("https://other.example/careers/5830044/role", company="Other Co"),  # same id, another employer
        _web("https://canonical.com/careers/5830045/role"),  # same employer, another id
        _web("https://canonical.com/careers/2026/role"),  # a year is no job id
        _board("lever:canonical:5830044", "https://jobs.lever.co/canonical/5830044"),  # board postings stay
        _web("https://canonical.com/careers/58300441/role"),  # the id must be a whole number, not a prefix
    ]
    assert same_job_id_copies(rows) == {}


def test_a_board_posting_id_in_the_query_string_counts_and_skipped_rows_are_ignored():
    web = _web("https://canonical.com/careers/job?gh_jid=5830044")
    assert same_job_id_copies([web, BOARD]) == {0: "greenhouse:canonical:5830044"}
    assert same_job_id_copies([web, BOARD], skip={1}) == {}
    assert same_job_id_copies([web, BOARD], skip={0}) == {}


def test_classify_drops_the_web_copy_before_evaluation_and_keeps_the_board_posting():
    rows = []
    for row in (WEB, BOARD):
        job = {**row["job"], "domain": row["job"]["apply_url"].split("/")[2], "remote_text": "Home based - EMEA",
               "body_text": "Own revenue accounting, IFRS 15 and the month-end close. Remote in EMEA.",
               "apply_available": True}
        rows.append({**row, "job": job})
    profile = {"criteria": {"role_focus_terms": ["revenue accounting manager"], "remote_policy": {"required": "any"}}}
    _kept, _ambiguous, discarded, reasons = classify_postings(rows, profile, 50)
    copies = [row for row in discarded if row["reason"] == EMPLOYER_COPY_REASON]
    assert [row["identity_key"] for row in copies] == [WEB["identity_key"]]
    assert reasons[EMPLOYER_COPY_REASON] == 1
    assert all(row.get("identity_key") != BOARD["identity_key"] for row in discarded)
