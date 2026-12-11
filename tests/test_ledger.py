from contextlib import closing
from datetime import UTC, datetime

from ultron.core.models import FinalRow, RunSummary
from ultron.storage import ledger


def _row(url="https://boards.greenhouse.io/acme/jobs/123"):
    return FinalRow(
        title="Data Engineer", company="Acme", apply_url=url, location="Remote",
        remote_policy="remote_eu", eligibility="confirmed", eligibility_evidence="",
        fit_signals=[], freshness="",
    )


def _times_seen(conn):
    return conn.execute("SELECT times_seen FROM jobs").fetchone()[0]


def test_record_occurrences_idempotent():
    with closing(ledger.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == ledger.SCHEMA_VERSION
        first = ledger.record_occurrences(conn, "run-1", [_row()])
        assert list(first.values()) == [True]
        again = ledger.record_occurrences(conn, "run-1", [_row()])
        assert _times_seen(conn) == 1
        assert list(again.values()) == [True]  # identical result on repeat
        other = ledger.record_occurrences(conn, "run-2", [_row()])
        assert list(other.values()) == [False]
        assert _times_seen(conn) == 2


def test_record_run_upsert():
    now = datetime.now(UTC)
    summary = RunSummary(
        run_id="run-1", started_at=now, ended_at=now, ats_pages_opened=3,
        roles_kept=5, discard_counts={"x": 1}, full_query_log=[],
    )
    with closing(ledger.connect()) as conn:
        ledger.record_run(conn, "run-1", summary, "p", "fast")
        ledger.record_run(conn, "run-1", summary, "p", "fast")
        assert conn.execute("SELECT COUNT(*), roles_kept FROM runs").fetchone() == (1, 5)


def test_backfilling_an_earlier_run_does_not_replace_the_latest_observation():
    earlier = datetime(2026, 8, 1, tzinfo=UTC)
    later = datetime(2026, 9, 1, tzinfo=UTC)
    job = _row()
    latest = job.model_copy(update={"title": "Data Platform Engineer"})

    with closing(ledger.connect()) as conn:
        for run_id, started, row in (("later", later, latest), ("earlier", earlier, job)):
            summary = RunSummary(run_id=run_id, started_at=started, ended_at=started, ats_pages_opened=1,
                                 roles_kept=1, discard_counts={}, full_query_log=[])
            ledger.record_run(conn, run_id, summary, "profile", "fast")
            ledger.record_occurrences(conn, run_id, [row])

        query = "SELECT first_seen_run_id, last_seen_run_id, title, first_seen, last_seen, times_seen FROM jobs"
        assert conn.execute(query).fetchone() == (
            "earlier", "later", latest.title, earlier.isoformat(), later.isoformat(), 2,
        )
        ledger.record_occurrences(conn, "later", [])
        assert conn.execute(query).fetchone() == (
            "earlier", "earlier", job.title, earlier.isoformat(), earlier.isoformat(), 1,
        )


def test_removal_restores_previous_details_and_preserves_review():
    from ultron.storage import review

    with closing(ledger.connect()) as conn:
        row = _row()
        [key] = ledger.record_occurrences(conn, "run-1", [row], profile_slug="first")
        newer = row.model_copy(update={"title": "New title"})
        ledger.record_occurrences(conn, "run-2", [newer], profile_slug="second")
        review.set_state(key, "shortlisted")
        review.add_note(key, "Keep this note")
        review.set_feedback(key, "relevant")

        ledger.record_occurrences(conn, "run-2", [])
        assert conn.execute("SELECT title, profile_slug, times_seen, last_seen_run_id FROM jobs").fetchall() == [
            (row.title, "first", 1, "run-1"),
        ]
        ledger.record_occurrences(conn, "run-1", [])
        assert conn.execute("SELECT count(*) FROM job_occurrences").fetchone() == (0,)
        [job] = review.list_jobs(state="shortlisted")
        assert job["times_seen"] == 0
        assert "Keep this note" in job["notes"]
        assert job["feedback_relevance"] == "relevant"


def test_a_kept_application_link_does_not_change_the_job_identity():
    board = "https://boards.greenhouse.io/acme/jobs/123"
    kept_link = _row("https://himalayas.app/companies/acme/jobs/ml-engineer?utm_source=himalayas")
    kept_link = kept_link.model_copy(update={"posting_url": board})
    with closing(ledger.connect()) as conn:
        first = ledger.record_occurrences(conn, "run-1", [_row(board)])
        second = ledger.record_occurrences(conn, "run-2", [kept_link])
        assert list(first) == list(second)
        assert list(second.values()) == [False]  # the same job, not a new one


def test_publication_keys_a_kept_application_link_by_the_posting_read(tmp_path):
    # Codex review of #208: publication and finalize must key rows exactly as the ledger does.
    from ultron.core.job_identity import final_row_identity
    from ultron.stages.final_helpers import row_identity

    board = "https://boards.greenhouse.io/acme/jobs/123"
    row = _row("https://himalayas.app/companies/acme/jobs/ml-engineer").model_copy(update={"posting_url": board})
    with closing(ledger.connect()) as conn:
        novelty = ledger.record_occurrences(conn, "run-1", [row])
    assert row_identity(row) == final_row_identity(row).identity_key == next(iter(novelty))
    assert final_row_identity(_row(board)).identity_key == row_identity(row)
