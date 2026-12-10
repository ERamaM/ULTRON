"""Minimal job history (SQLite) at ``$ULTRON_HOME/ultron.sqlite3``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ultron.core.job_identity import canonical_job_identity, final_row_identity
from ultron.core.models import FinalRow, RunSummary
from ultron.infra import home
from ultron.infra.file_lock import open_file_lock
from ultron.storage.board_catalog import create_tables as create_catalog_tables

SCHEMA_VERSION = 11

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS jobs (
    identity_key TEXT PRIMARY KEY,
    canonical_url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    times_seen INTEGER NOT NULL DEFAULT 0,
    review_state TEXT NOT NULL DEFAULT 'unreviewed'
);
CREATE TABLE IF NOT EXISTS job_occurrences (
    identity_key TEXT NOT NULL,
    run_id TEXT NOT NULL,
    PRIMARY KEY (identity_key, run_id)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    profile_slug TEXT NOT NULL DEFAULT '',
    preset TEXT NOT NULL DEFAULT '',
    created_at TEXT,
    finished_at TEXT,
    roles_kept INTEGER NOT NULL DEFAULT 0,
    discard_counts_json TEXT NOT NULL DEFAULT '{}'
);
"""


_JOBS_V2 = """
CREATE TABLE jobs_v2 (
    identity_key TEXT PRIMARY KEY,
    canonical_url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    times_seen INTEGER NOT NULL DEFAULT 0,
    review_state TEXT NOT NULL DEFAULT 'unreviewed'
        CHECK (review_state IN ('unreviewed', 'shortlisted', 'applied', 'rejected', 'archived')),
    location TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT '',
    source_key TEXT NOT NULL DEFAULT '',
    first_seen_run_id TEXT,
    last_seen_run_id TEXT,
    review_changed_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    match_score INTEGER,
    match_band TEXT,
    profile_slug TEXT NOT NULL DEFAULT ''
)
"""

_V2_TABLES = (
    """CREATE TABLE IF NOT EXISTS job_feedback (
    identity_key TEXT PRIMARY KEY REFERENCES jobs(identity_key),
    relevance TEXT NOT NULL CHECK (relevance IN ('relevant', 'not_relevant', 'uncertain')),
    reason_code TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    labeled_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS saved_searches (
    name TEXT PRIMARY KEY,
    profile_slug TEXT NOT NULL DEFAULT '',
    preset TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    overrides_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS diagnostics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submitted_url TEXT NOT NULL DEFAULT '',
    identity_key TEXT NOT NULL DEFAULT '',
    first_failed_stage TEXT NOT NULL DEFAULT '',
    reason_code TEXT NOT NULL DEFAULT '',
    trace_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
)""",
)

# One row per (profile, seed, finalized run): the run queried the seed and kept ``kept`` of its postings.
# Attempts and keeps are aggregates over runs, so re-finalizing a run replaces its rows instead of double-counting.
_SEED_YIELD_RUNS = """CREATE TABLE IF NOT EXISTS seed_yield_runs (
    profile_slug TEXT NOT NULL,
    seed_key TEXT NOT NULL,
    run_id TEXT NOT NULL,
    kept INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_slug, seed_key, run_id)
)"""

# Scout mode (v6): the watchlist of boards per profile, postings found by ``ultron watch`` and waiting for an
# agent, and the agent's last verdict per profile and posting (the memory a later scout run starts from).
_SCOUT_TABLES = (
    """CREATE TABLE IF NOT EXISTS watchlist (
    profile_slug TEXT NOT NULL,
    seed_key TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'watch' CHECK (state IN ('watch', 'blocked')),
    added_by TEXT NOT NULL DEFAULT 'user',
    added_at TEXT NOT NULL,
    PRIMARY KEY (profile_slug, seed_key)
)""",
    """CREATE TABLE IF NOT EXISTS watch_pending (
    profile_slug TEXT NOT NULL,
    identity_key TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    found_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'queued')),
    run_id TEXT,
    PRIMARY KEY (profile_slug, identity_key)
)""",
    """CREATE TABLE IF NOT EXISTS scout_verdicts (
    profile_slug TEXT NOT NULL,
    identity_key TEXT NOT NULL,
    verdict TEXT NOT NULL,
    discard_category TEXT NOT NULL DEFAULT '',
    priority INTEGER,
    content_hash TEXT NOT NULL DEFAULT '',
    profile_hash TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    row_json TEXT,
    run_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (profile_slug, identity_key)
)""",
)

_V1_COLUMNS = "identity_key, canonical_url, title, company, first_seen, last_seen, times_seen, review_state"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _backup(conn: sqlite3.Connection, target_version: int) -> Path:
    """Copy the ledger to ``backups/`` and verify the copy; raises if it is not sound."""
    filename = conn.execute("PRAGMA database_list").fetchone()[2]
    folder = (Path(filename).parent if filename else home.ultron_home()) / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    target = folder / f"ultron-{stamp}-pre-v{target_version}.sqlite3"
    expected = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    with closing(sqlite3.connect(target)) as dest:
        conn.backup(dest)
    with closing(sqlite3.connect(target)) as check:
        ok = check.execute("PRAGMA integrity_check").fetchone()[0]
        count = check.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    if ok != "ok" or count != expected:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"ledger backup verification failed ({ok}, {count} != {expected} jobs)")
    return target


def _run_pick(order: str) -> str:
    return (
        "(SELECT o.run_id FROM job_occurrences o LEFT JOIN runs r ON r.run_id = o.run_id"
        f" WHERE o.identity_key = jobs.identity_key ORDER BY r.created_at {order}, o.run_id {order} LIMIT 1)"
    )


def _create_v1(conn: sqlite3.Connection) -> None:
    """Create the v1 tables inside the caller's transaction (``executescript`` would commit)."""
    for statement in _SCHEMA_V1.split(";"):
        if statement.strip():
            conn.execute(statement)


def _apply_v2(conn: sqlite3.Connection) -> None:
    """Rebuild ``jobs`` with the v2 columns/CHECK and add the new tables (inside the caller's transaction)."""
    conn.execute("DROP TABLE IF EXISTS jobs_v2")
    conn.execute(_JOBS_V2)
    conn.execute(
        f"INSERT INTO jobs_v2 ({_V1_COLUMNS}, first_seen_run_id, last_seen_run_id)"
        f" SELECT {_V1_COLUMNS}, {_run_pick('ASC')}, {_run_pick('DESC')} FROM jobs"
    )
    conn.execute("DROP TABLE jobs")
    conn.execute("ALTER TABLE jobs_v2 RENAME TO jobs")
    for statement in _V2_TABLES:
        conn.execute(statement)


def _apply_v3(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE job_occurrences ADD COLUMN is_new INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE job_occurrences ADD COLUMN seen_at TEXT")
    conn.execute("ALTER TABLE job_occurrences ADD COLUMN details_json TEXT")
    conn.execute("CREATE INDEX job_occurrences_run ON job_occurrences (run_id)")
    conn.execute(
        "UPDATE job_occurrences AS o SET is_new = rowid = (SELECT MIN(prior.rowid)"
        " FROM job_occurrences prior WHERE prior.identity_key = o.identity_key),"
        " seen_at = COALESCE((SELECT CASE WHEN j.first_seen_run_id = o.run_id THEN j.first_seen"
        " WHEN j.last_seen_run_id = o.run_id THEN j.last_seen END FROM jobs j WHERE j.identity_key = o.identity_key),"
        " (SELECT finished_at FROM runs WHERE run_id = o.run_id))"
    )
    columns = ", ".join(f"j.{column}" for column in _JOB_DETAILS if column not in _JOB_DATE_DETAILS)
    conn.execute(
        f"UPDATE job_occurrences AS o SET details_json = (SELECT json_array({columns}) FROM jobs j"
        " WHERE j.identity_key = o.identity_key AND j.last_seen_run_id = o.run_id)"
    )


def _apply_v4(conn: sqlite3.Connection) -> None:
    conn.execute(_SEED_YIELD_RUNS)
    conn.execute("CREATE INDEX IF NOT EXISTS seed_yield_runs_run ON seed_yield_runs (run_id)")


_IDENTITY_TABLES = ("jobs", "job_occurrences", "job_feedback", "diagnostics")


def _apply_v8(conn: sqlite3.Connection) -> None:
    """v8: the publication, update and unverified dates of each job."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    for column in _JOB_DATE_DETAILS:
        if column not in columns:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")


def _apply_v6(conn: sqlite3.Connection) -> None:
    for statement in _SCOUT_TABLES:
        conn.execute(statement)


def _apply_v5(conn: sqlite3.Connection) -> None:
    """Re-key jobs stored under a URL identity that now has a vendor identity (e.g. SmartRecruiters, Teamtailor).

    Review state, notes, feedback, occurrences and diagnostics move with the job, so a rediscovered posting is
    not recorded as a new, unreviewed job. A job whose new key already exists is left as it is (never merged).
    """
    rows = conn.execute(
        "SELECT identity_key, canonical_url, source_type, source_key FROM jobs WHERE identity_key LIKE 'url://%'"
    ).fetchall()
    for old, url, source_type, source_key in rows:
        # The stored source hints give the same identity the job gets when it is recorded again.
        new = canonical_job_identity(url or "", source_type=source_type or "", source_key=source_key or "").identity_key
        if not new or new == old or new.startswith("url://"):
            continue
        if conn.execute("SELECT 1 FROM jobs WHERE identity_key = ?", (new,)).fetchone():
            continue
        for table in _IDENTITY_TABLES:
            conn.execute(f"UPDATE {table} SET identity_key = ? WHERE identity_key = ?", (new, old))


def _apply_search_scope(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS run_scopes (
        run_id TEXT PRIMARY KEY,
        profile_slug TEXT NOT NULL,
        saved_search_id TEXT,
        created_at TEXT
    )""")
    conn.execute(
        "INSERT OR IGNORE INTO run_scopes (run_id, profile_slug, created_at)"
        " SELECT run_id, profile_slug, created_at FROM runs"
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS profile_job_feedback (
        identity_key TEXT NOT NULL REFERENCES jobs(identity_key),
        profile_slug TEXT NOT NULL,
        relevance TEXT NOT NULL CHECK (relevance IN ('relevant', 'not_relevant', 'uncertain')),
        reason_code TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        labeled_at TEXT NOT NULL,
        PRIMARY KEY (identity_key, profile_slug)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS runs_saved_search ON run_scopes(saved_search_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS runs_profile ON run_scopes(profile_slug, created_at)")


def _apply_v9(conn: sqlite3.Connection) -> None:
    """Rebuild jobs with the interview state, preserving columns and explicit indexes."""
    indexes = [row[0] for row in conn.execute(
        "SELECT sql FROM sqlite_schema WHERE tbl_name = 'jobs' AND type = 'index' AND sql IS NOT NULL ORDER BY name"
    )]
    date_columns = ",\n    ".join(f"{column} TEXT" for column in _JOB_DATE_DETAILS)
    schema = _JOBS_V2.replace("jobs_v2", "jobs_v9", 1).replace("'applied', 'rejected'", "'applied', 'interview', 'rejected'")
    conn.execute(schema.rstrip()[:-1].rstrip() + ",\n    " + date_columns + "\n)")
    columns = ", ".join(row[1] for row in conn.execute("PRAGMA table_info(jobs_v9)"))
    conn.execute(f"INSERT INTO jobs_v9 ({columns}) SELECT {columns} FROM jobs")
    conn.execute("DROP TABLE jobs")
    conn.execute("ALTER TABLE jobs_v9 RENAME TO jobs")
    for statement in indexes:
        conn.execute(statement)


def _apply_v10(conn: sqlite3.Connection) -> None:
    """v10: the board catalog (board listings, per-profile role-family counts and tried board leads)."""
    create_catalog_tables(conn)


def _apply_v11(conn: sqlite3.Connection) -> None:
    """Preserve watchlist locators separately from normalized ledger keys."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(watchlist)")}
    if "board_identifier" not in columns:
        conn.execute("ALTER TABLE watchlist ADD COLUMN board_identifier TEXT NOT NULL DEFAULT ''")


def migrate(conn: sqlite3.Connection) -> int:
    """Upgrade the ledger in one locked transaction, retaining foreign-key enforcement."""
    conn.commit()
    if _version(conn) >= SCHEMA_VERSION:
        return _version(conn)
    checks_foreign_keys = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    # SQLite's table-rebuild procedure requires disabling foreign keys before BEGIN.
    if checks_foreign_keys:
        conn.execute("PRAGMA foreign_keys = OFF")
    try:
        return _migrate_locked(conn, checks_foreign_keys)
    finally:
        if checks_foreign_keys:
            conn.execute("PRAGMA foreign_keys = ON")


def _migrate_locked(conn: sqlite3.Connection, check_foreign_keys: bool) -> int:
    """Bring the ledger up to ``SCHEMA_VERSION`` (forward only); backs up first. Returns the final version.

    Creation and every upgrade run in one ``BEGIN IMMEDIATE`` transaction; the version is re-read after the
    write lock is taken, so a concurrent process that migrated first turns this call into a no-op (R5).
    """
    conn.commit()
    version = _version(conn)
    if version >= SCHEMA_VERSION:
        return version  # lock-free fast path
    backed_up = set()
    while True:
        if 0 < version < SCHEMA_VERSION and version not in backed_up:
            _backup(conn, version + 1)  # outside the lock; a spare backup after a lost race is harmless
            backed_up.add(version)
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = _version(conn)
            if 0 < version < SCHEMA_VERSION and version not in backed_up:
                conn.execute("ROLLBACK")
                continue
            if version == 0:
                _create_v1(conn)
                version = 1
            if version == 1:
                _apply_v2(conn)
                version = 2
            if version == 2:
                _apply_v3(conn)
                version = 3
            if version == 3:
                _apply_v4(conn)
                version = 4
            if version == 4:
                _apply_v5(conn)
                version = 5
            if version == 5:
                _apply_v6(conn)
                version = 6
            if version == 6:
                _apply_search_scope(conn)
                version = 7
            if version == 7:
                _apply_v8(conn)
                version = 8
            if version == 8:
                _apply_v9(conn)
                version = 9
            if version == 9:
                _apply_v10(conn)
                version = 10
            if version == 10:
                _apply_v11(conn)
                version = 11
                conn.execute(f"PRAGMA user_version = {version}")
            if check_foreign_keys and conn.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("ledger migration failed foreign key validation")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return version


class _LedgerConnection(sqlite3.Connection):
    lease: sqlite3.Connection

    def close(self) -> None:
        super().close()
        self.lease.close()


def lock_path(path: Path) -> Path:
    """Path of the shared restore lock for this ledger file."""
    target = path.resolve()
    return target.with_name(f".{target.name}.lock")


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open and migrate a ledger under a shared restore lock. Callers must close it."""
    target = Path(path) if path is not None else home.ultron_home() / "ultron.sqlite3"
    lease = open_file_lock(lock_path(target), exclusive=False)
    try:
        conn = sqlite3.connect(target, factory=_LedgerConnection)
    except BaseException:
        lease.close()
        raise
    conn.lease = lease
    try:
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


_JOB_DATE_DETAILS = ("published_at", "updated_at", "unverified_date")
_JOB_DETAILS = (
    "canonical_url", "title", "company", "location", "source_type", "source_key",
    "match_score", "match_band", "profile_slug", *_JOB_DATE_DETAILS,
)
_SET_DETAILS = ", ".join(f"{column} = ?" for column in _JOB_DETAILS)


def _expand_snapshot(payload: str) -> list:
    values = json.loads(payload)[:len(_JOB_DETAILS)]
    return values + [None] * (len(_JOB_DETAILS) - len(values))


def first_observations(conn: sqlite3.Connection, run_id: str) -> dict[str, str]:
    """Return the ledger's first observation for vacancies in a run."""
    return dict(conn.execute(
        "SELECT j.identity_key, j.first_seen FROM job_occurrences o JOIN jobs j USING (identity_key)"
        " WHERE o.run_id = ?", (run_id,),
    ))


def occurrence_details(payload: str | None) -> dict:
    """Decode a vacancy occurrence snapshot using its original field order."""
    if not payload:
        return {}
    fields = (*_JOB_DETAILS, "unverified_employer")
    return dict(zip(fields, json.loads(payload), strict=False))


def _remove_occurrence(conn: sqlite3.Connection, run_id: str, key: str) -> None:
    conn.execute("DELETE FROM job_occurrences WHERE run_id = ? AND identity_key = ?", (run_id, key))
    first = conn.execute(
        "SELECT run_id, seen_at FROM job_occurrences WHERE identity_key = ? ORDER BY rowid LIMIT 1",
        (key,),
    ).fetchone()
    last = conn.execute(
        "SELECT run_id, seen_at, details_json FROM job_occurrences WHERE identity_key = ? ORDER BY rowid DESC LIMIT 1",
        (key,),
    ).fetchone()
    first_run, first_seen = first or (None, None)
    last_run, last_seen, details = last or (None, None, None)
    if details is not None:
        conn.execute(
            f"UPDATE jobs SET {_SET_DETAILS} WHERE identity_key = ? AND last_seen_run_id = ?",
            (*_expand_snapshot(details), key, run_id),
        )
    conn.execute(
        "UPDATE jobs SET times_seen = MAX(0, times_seen - 1),"
        " first_seen = CASE WHEN first_seen_run_id = ? THEN COALESCE(?, first_seen) ELSE first_seen END,"
        " last_seen = CASE WHEN last_seen_run_id = ? THEN COALESCE(?, last_seen) ELSE last_seen END,"
        " first_seen_run_id = CASE WHEN first_seen_run_id = ? THEN ? ELSE first_seen_run_id END,"
        " last_seen_run_id = CASE WHEN last_seen_run_id = ? THEN ? ELSE last_seen_run_id END"
        " WHERE identity_key = ?",
        (run_id, first_seen, run_id, last_seen, run_id, first_run, run_id, last_run, key),
    )
    conn.execute(
        "DELETE FROM jobs WHERE identity_key = ? AND times_seen = 0 AND review_state = 'unreviewed'"
        " AND review_changed_at IS NULL AND notes = ''"
        " AND NOT EXISTS (SELECT 1 FROM job_feedback WHERE identity_key = ?)"
        " AND NOT EXISTS (SELECT 1 FROM profile_job_feedback WHERE identity_key = ?)",
        (key, key, key),
    )


def _record_occurrences(
    conn: sqlite3.Connection, run_id: str, rows: list[FinalRow], profile_slug: str,
) -> dict[str, bool]:
    previous = dict(conn.execute("SELECT identity_key, is_new FROM job_occurrences WHERE run_id = ?", (run_id,)))
    result: dict[str, bool] = {}
    now = _now()
    for row in rows:
        ident = final_row_identity(row)
        key = ident.identity_key
        if key in result:
            continue
        details = (
            ident.canonical_url, row.title, row.company, row.location, row.source_type, row.source_key,
            row.match_score, row.match_band, profile_slug,
            row.published_at, row.updated_at, row.unverified_date,
        )
        # Older snapshots lack the appended flag. It is not a jobs-table column.
        snapshot = json.dumps((*details, row.unverified_employer), ensure_ascii=False)
        if key in previous:
            result[key] = bool(previous[key])
            conn.execute(
                "UPDATE job_occurrences SET details_json = ? WHERE identity_key = ? AND run_id = ?",
                (snapshot, key, run_id),
            )
            conn.execute(
                f"UPDATE jobs SET {_SET_DETAILS} WHERE identity_key = ? AND last_seen_run_id = ?",
                (*details, key, run_id),
            )
            continue

        result[key] = conn.execute(
            "SELECT 1 FROM job_occurrences WHERE identity_key = ? LIMIT 1", (key,),
        ).fetchone() is None
        conn.execute(
            "INSERT INTO job_occurrences (identity_key, run_id, is_new, seen_at, details_json) VALUES (?, ?, ?, ?, ?)",
            (key, run_id, result[key], now, snapshot),
        )
        columns = ", ".join(_JOB_DETAILS)
        placeholders = ", ".join("?" for _ in details)
        updates = ", ".join(f"{column} = excluded.{column}" for column in _JOB_DETAILS)
        conn.execute(
            f"INSERT INTO jobs (identity_key, first_seen, last_seen, times_seen, first_seen_run_id, last_seen_run_id, {columns})"
            f" VALUES (?, ?, ?, 1, ?, ?, {placeholders})"
            " ON CONFLICT(identity_key) DO UPDATE SET times_seen = times_seen + 1, last_seen = excluded.last_seen,"
            " first_seen = CASE WHEN jobs.times_seen = 0 THEN excluded.first_seen ELSE jobs.first_seen END,"
            " last_seen_run_id = excluded.last_seen_run_id,"
            " first_seen_run_id = COALESCE(jobs.first_seen_run_id, excluded.first_seen_run_id),"
            f" {updates}",
            (key, now, now, run_id, run_id, *details),
        )
    for key in previous.keys() - result.keys():
        _remove_occurrence(conn, run_id, key)
    return result


def record_occurrences(
    conn: sqlite3.Connection, run_id: str, rows: list[FinalRow], *, profile_slug: str = ""
) -> dict[str, bool]:
    """Replace a run's occurrences and return the novelty recorded when each was added."""
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        return _record_occurrences(conn, run_id, rows, profile_slug)


def _record_run(
    conn: sqlite3.Connection, run_id: str, summary: RunSummary, profile_slug: str, preset: str,
    saved_search_id: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO runs (run_id, profile_slug, preset, created_at, finished_at, roles_kept, discard_counts_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(run_id) DO UPDATE SET profile_slug = excluded.profile_slug, preset = excluded.preset,"
        " created_at = excluded.created_at, finished_at = excluded.finished_at,"
        " roles_kept = excluded.roles_kept, discard_counts_json = excluded.discard_counts_json",
        (
            run_id, profile_slug, preset, summary.started_at.isoformat(), summary.ended_at.isoformat(),
            summary.roles_kept, json.dumps(summary.discard_counts, ensure_ascii=False),
        ),
    )


    conn.execute(
        "INSERT INTO run_scopes (run_id, profile_slug, saved_search_id, created_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(run_id) DO UPDATE SET profile_slug = excluded.profile_slug,"
        " saved_search_id = COALESCE(excluded.saved_search_id, run_scopes.saved_search_id),"
        " created_at = excluded.created_at",
        (run_id, profile_slug, saved_search_id, summary.started_at.isoformat()),
    )


def record_run(conn: sqlite3.Connection, run_id: str, summary: RunSummary, profile_slug: str, preset: str) -> None:
    """Insert or update metadata for ``run_id`` in the SQLite ledger."""
    with conn:
        _record_run(conn, run_id, summary, profile_slug, preset)


def _record_seed_yield(conn: sqlite3.Connection, run_id: str, profile_slug: str, kept: dict[str, int]) -> None:
    conn.execute("DELETE FROM seed_yield_runs WHERE run_id = ?", (run_id,))
    conn.executemany(
        "INSERT INTO seed_yield_runs (profile_slug, seed_key, run_id, kept) VALUES (?, ?, ?, ?)",
        [(profile_slug, key, run_id, max(0, int(count))) for key, count in sorted(kept.items())],
    )


def seed_yields(conn: sqlite3.Connection, profile_slug: str) -> dict[str, tuple[int, int]]:
    """``{seed_key: (attempts, keeps)}`` for a profile: runs that queried the seed, and those that kept a posting."""
    return {
        key: (attempts, keeps)
        for key, attempts, keeps in conn.execute(
            "SELECT seed_key, COUNT(*), SUM(kept > 0) FROM seed_yield_runs WHERE profile_slug = ? GROUP BY seed_key",
            (profile_slug,),
        )
    }


def saved_search_identity(name: str, created_at: str) -> str:
    """Identify a saved search definition by its name and creation timestamp."""
    return json.dumps([name, created_at], separators=(",", ":"), ensure_ascii=False)


def new_keys_in_saved_search(conn: sqlite3.Connection, run_id: str) -> set[str]:
    """Return vacancy identities making their first appearance in this saved search."""
    return {row[0] for row in conn.execute(
        "SELECT o.identity_key FROM job_occurrences o JOIN run_scopes current ON current.run_id = o.run_id"
        " WHERE o.run_id = ? AND current.saved_search_id IS NOT NULL AND NOT EXISTS ("
        " SELECT 1 FROM job_occurrences older JOIN run_scopes prior ON prior.run_id = older.run_id"
        " WHERE older.identity_key = o.identity_key AND prior.saved_search_id = current.saved_search_id"
        " AND (prior.created_at, prior.run_id) < (current.created_at, current.run_id))",
        (run_id,),
    )}


def vacancy_snapshot_runs(conn: sqlite3.Connection, identity_key: str, canonical_url: str) -> tuple[str, list[str]]:
    """Find the stable identity and all recorded run IDs that can contain its local posting snapshot."""
    row = conn.execute(
        "SELECT identity_key FROM jobs WHERE identity_key = ? OR canonical_url = ?"
        " ORDER BY (identity_key = ?) DESC, last_seen DESC, identity_key LIMIT 1",
        (identity_key, canonical_url, identity_key),
    ).fetchone()
    key = row[0] if row else identity_key
    return key, [item[0] for item in conn.execute(
        "SELECT run_id FROM job_occurrences WHERE identity_key = ? ORDER BY run_id DESC", (key,),
    )]


@contextmanager
def finalized_run_transaction(
    conn: sqlite3.Connection, summary: RunSummary, rows: list[FinalRow], *, profile_slug: str, preset: str,
    seed_kept: dict[str, int] | None = None, saved_search_id: str | None = None,
) -> Iterator[dict[str, bool]]:
    """Record history and yield novelty flags before committing the transaction."""
    with conn:
        _record_run(conn, summary.run_id, summary, profile_slug, preset, saved_search_id)
        if seed_kept is not None:
            _record_seed_yield(conn, summary.run_id, profile_slug, seed_kept)
        yield _record_occurrences(conn, summary.run_id, rows, profile_slug)


def record_finalized_run(
    conn: sqlite3.Connection, summary: RunSummary, rows: list[FinalRow], *, profile_slug: str, preset: str,
    seed_kept: dict[str, int] | None = None, saved_search_id: str | None = None,
) -> dict[str, bool]:
    """Record a run and its occurrences, and return the committed novelty flags."""
    with finalized_run_transaction(conn, summary, rows, profile_slug=profile_slug, preset=preset,
                                   seed_kept=seed_kept, saved_search_id=saved_search_id) as novelty:
        return novelty
