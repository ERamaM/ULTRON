"""The board catalog in the ledger: what each queried ATS board lists, its role families per profile and board leads.

``discover ats`` writes one ``LISTINGS_FILE`` row per board it queried (its posting count, a bounded sample of its
titles, and how many matched the run's profile); finalize records them here in the run's ledger transaction. The
titles are profile-independent evidence, so a profile created later can still tell which boards list its role
family (``stages.board_catalog``). ``board_family_counts`` keeps, per board and profile, how many titles of the
profile's role family the board listed, under the fingerprint of the profile's role terms. ``board_leads`` remembers
the board leads ``stages.board_leads`` tried, so a lead that found no board is not retried every run.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# Per run folder: one row per queried board, written by ``discover ats``.
LISTINGS_FILE = "board_listings.jsonl"
# Titles kept per board, and characters per title.
MAX_LISTING_TITLES = 200
MAX_TITLE_CHARS = 160

CATALOG_TABLES = (
    """CREATE TABLE IF NOT EXISTS board_listings (
    seed_key TEXT PRIMARY KEY,
    company TEXT NOT NULL DEFAULT '',
    listed INTEGER NOT NULL DEFAULT 0,
    titles_json TEXT NOT NULL DEFAULT '[]',
    run_id TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL DEFAULT ''
)""",
    """CREATE TABLE IF NOT EXISTS board_family_counts (
    seed_key TEXT NOT NULL,
    profile_slug TEXT NOT NULL,
    fingerprint TEXT NOT NULL DEFAULT '',
    candidates INTEGER NOT NULL DEFAULT 0,
    matched INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (seed_key, profile_slug)
)""",
    """CREATE TABLE IF NOT EXISTS board_leads (
    lead_key TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '',
    tried_at TEXT NOT NULL DEFAULT ''
)""",
)


@dataclass(frozen=True, slots=True)
class BoardListing:
    """A board's last recorded listing: its posting count and a sample of its titles."""

    seed_key: str
    company: str
    listed: int
    titles: tuple[str, ...]


def create_tables(conn: sqlite3.Connection) -> None:
    """Create the catalog tables when missing (inside the caller's transaction)."""
    for statement in CATALOG_TABLES:
        conn.execute(statement)


def title_sample(titles: Iterable[object]) -> list[str]:
    """Distinct non-empty titles in order, each cut to ``MAX_TITLE_CHARS``, at most ``MAX_LISTING_TITLES``."""
    out: dict[str, None] = {}
    for title in titles:
        text = " ".join(str(title or "").split())[:MAX_TITLE_CHARS]
        if text:
            out.setdefault(text, None)
        if len(out) >= MAX_LISTING_TITLES:
            break
    return list(out)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _int(value: object) -> int:
    try:
        return max(0, int(value))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0


def record_run_listings(conn: sqlite3.Connection, run_id: str, profile_slug: str,
                        rows: Iterable[Mapping[str, Any]]) -> int:
    """Record a run's ``LISTINGS_FILE`` rows; returns how many boards were recorded.

    A board's new listing replaces its old one; when its title sample changed, the family counts cached from the old
    one are dropped. The run's own profile keeps a fresh count, the titles that matched it in this run.
    """
    now = _now()
    recorded = 0
    for row in rows:
        key = str(row.get("seed_key") or "").strip()
        if not key:
            continue
        titles_json = json.dumps(title_sample(row.get("titles") or []), ensure_ascii=False)
        old = conn.execute("SELECT titles_json FROM board_listings WHERE seed_key = ?", (key,)).fetchone()
        conn.execute(
            "INSERT INTO board_listings (seed_key, company, listed, titles_json, run_id, observed_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(seed_key) DO UPDATE SET company = excluded.company,"
            " listed = excluded.listed, titles_json = excluded.titles_json, run_id = excluded.run_id,"
            " observed_at = excluded.observed_at",
            (key, str(row.get("company") or ""), _int(row.get("listed")), titles_json, run_id, now),
        )
        if old is not None and old[0] != titles_json:
            conn.execute("DELETE FROM board_family_counts WHERE seed_key = ?", (key,))
        fingerprint = str(row.get("fingerprint") or "")
        if fingerprint:
            matched = _int(row.get("matched"))
            candidates = max(matched, _int(row.get("candidates")))
            store_family_count(conn, key, profile_slug, fingerprint, candidates=candidates, matched=matched, now=now)
        recorded += 1
    return recorded


def read_listings(conn: sqlite3.Connection) -> dict[str, BoardListing]:
    """Every recorded board listing, by seed key."""
    out: dict[str, BoardListing] = {}
    for key, company, listed, titles_json in conn.execute(
        "SELECT seed_key, company, listed, titles_json FROM board_listings"
    ):
        try:
            titles = json.loads(titles_json or "[]")
        except ValueError:
            titles = []
        out[key] = BoardListing(key, company or "", _int(listed),
                                tuple(str(t) for t in titles if isinstance(t, str)) if isinstance(titles, list) else ())
    return out


def store_family_count(conn: sqlite3.Connection, seed_key: str, profile_slug: str, fingerprint: str, *,
                       candidates: int, matched: int, now: str | None = None) -> None:
    """Store how many titles of the profile's role family a board lists (``candidates`` named one of its words)."""
    conn.execute(
        "INSERT INTO board_family_counts (seed_key, profile_slug, fingerprint, candidates, matched, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(seed_key, profile_slug) DO UPDATE SET"
        " fingerprint = excluded.fingerprint, candidates = excluded.candidates, matched = excluded.matched,"
        " updated_at = excluded.updated_at",
        (seed_key, profile_slug, fingerprint, _int(candidates), _int(matched), now or _now()),
    )


def read_family_counts(conn: sqlite3.Connection, profile_slug: str, fingerprint: str, *,
                       legacy_fingerprint: str | None = None) -> dict[str, tuple[int, int]]:
    """Read counts under the current fingerprint and conclusive counts under the optional legacy fingerprint.

    The legacy budget could record a partial miss. A positive result or a sample with at most one candidate
    was conclusive because the matcher had at least one check left when it started a board.
    """
    return {key: (_int(candidates), _int(matched)) for key, candidates, matched in conn.execute(
        "SELECT seed_key, candidates, matched FROM board_family_counts WHERE profile_slug = ?"
        " AND (fingerprint = ? OR (fingerprint = ? AND (matched > 0 OR candidates <= 1)))",
        (profile_slug, fingerprint, legacy_fingerprint),
    )}


# A lead that found no board waits this long before it is tried again, and is dropped after this many tries.
LEAD_RETRY_AFTER = timedelta(days=14)
LEAD_MAX_ATTEMPTS = 2


def leads_to_skip(conn: sqlite3.Connection, now: datetime | None = None) -> frozenset[str]:
    """Lead keys not to try now: verified ones, ones tried ``LEAD_MAX_ATTEMPTS`` times, or tried too recently."""
    now = now or datetime.now(UTC)
    skip: set[str] = set()
    for key, attempts, status, tried_at in conn.execute(
        "SELECT lead_key, attempts, status, tried_at FROM board_leads"
    ):
        try:
            tried = datetime.fromisoformat(tried_at)
        except (TypeError, ValueError):
            tried = datetime.min.replace(tzinfo=UTC)
        if tried.tzinfo is None:
            tried = tried.replace(tzinfo=UTC)
        if status == "verified" or _int(attempts) >= LEAD_MAX_ATTEMPTS or now - tried < LEAD_RETRY_AFTER:
            skip.add(key)
    return frozenset(skip)


def record_lead_attempts(conn: sqlite3.Connection, outcomes: Mapping[str, str]) -> None:
    """Count one try of each lead key in ``outcomes`` with its status (``verified`` or the reason it failed)."""
    now = _now()
    conn.executemany(
        "INSERT INTO board_leads (lead_key, attempts, status, tried_at) VALUES (?, 1, ?, ?)"
        " ON CONFLICT(lead_key) DO UPDATE SET attempts = board_leads.attempts + 1, status = excluded.status,"
        " tried_at = excluded.tried_at",
        [(key, status, now) for key, status in sorted(outcomes.items())],
    )
