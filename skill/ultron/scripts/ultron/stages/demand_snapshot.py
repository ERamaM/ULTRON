"""Recover legacy demand only from a successfully fetched feed candidate and its confirmed ATS replacement."""

from __future__ import annotations

from pathlib import Path

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.demand import RoleFamilyTitles, candidate_title, demand_board_keys
from ultron.core.feeds.role_search import SOURCES as ROLE_SOURCES
from ultron.stages.board_leads import enabled_feed_ids, row_lead
from ultron.stages.candidates import candidate_identity
from ultron.stages.feed_sources import ROLE_SOURCE_PREFIX
from ultron.storage import runs

DEMAND_BOARDS_FILE = "demand_boards.jsonl"
_LEGACY_STAGES = {"discover_feeds", "discover_ats", "fetch"}
_CANDIDATE_URL_FIELDS = ("normalized_url", "listing_url", "application_url")


def _ats_identity(row: dict) -> tuple[str, str] | None:
    if row.get("source_type") != "ats_api" or row.get("unverified_employer") is not False:
        return None
    vendor, _, board = str(row.get("source_key") or "").partition(":")
    url = str(row.get("source_url") or "")
    if not (vendor and board and url) or is_blocked_source(url):
        return None
    ownership = seed_identity(vendor, board)
    seed = extract_seed_from_url(url, "")
    if seed is None or seed_identity(seed.ats, seed.board_identifier) != ownership:
        return None
    return ":".join(ownership), candidate_identity(row)


def _feed_identity(posting: dict, titles: RoleFamilyTitles, feed_ids: frozenset[str]) -> tuple[str, str] | None:
    candidate, job = posting.get("candidate"), posting.get("job")
    if not isinstance(candidate, dict) or not isinstance(job, dict):
        return None
    if not str(candidate.get("source_type") or "").startswith("feed:"):
        return None
    if any(is_blocked_source(str(candidate.get(field) or "")) for field in _CANDIDATE_URL_FIELDS):
        return None
    if not titles.matches(candidate_title(candidate)) or not titles.matches(str(job.get("title") or "")):
        return None
    lead = row_lead(candidate, feed_ids)
    apply_url = str(job.get("apply_url") or "")
    if lead is None or not apply_url or is_blocked_source(apply_url):
        return None
    board = seed_identity(lead.ats, lead.board)
    seed = extract_seed_from_url(apply_url, "")
    if seed is None or seed_identity(seed.ats, seed.board_identifier) != board:
        return None
    identity = candidate_identity(candidate)
    if posting.get("identity_key") != identity or candidate_identity({"source_url": apply_url}) != identity:
        return None
    return ":".join(board), identity


def recover_legacy_feed_demand(out_dir: Path, run: dict, candidates: list[dict]) -> frozenset[str]:
    """Recover boards whose successfully fetched feed candidate became a verified ATS candidate before snapshots.

    The posting snapshot and candidate must carry the same job identity and exact board. An existing demand
    snapshot, even empty, is authoritative. The next discovery writes recovered boards through its usual path.
    """
    if (out_dir / DEMAND_BOARDS_FILE).exists() or not _LEGACY_STAGES <= set(run.get("stages_done") or ()):
        return frozenset()
    replacements = {key for row in candidates if (key := _ats_identity(row)) is not None}
    if not replacements:
        return frozenset()
    role_feed_ids = frozenset(f"{ROLE_SOURCE_PREFIX}{source.name}" for source in ROLE_SOURCES if not source.keyed)
    feed_ids = enabled_feed_ids() | role_feed_ids
    titles = RoleFamilyTitles.from_profile(run.get("profile_snapshot"))
    try:
        rows = runs.read_jsonl_skipping_damaged(out_dir / "postings.jsonl")
    except OSError:
        return frozenset()
    recovered = frozenset(key[0] for row in rows if (key := _feed_identity(row, titles, feed_ids)) in replacements)
    return recovered - demand_board_keys(candidates, titles) if recovered else recovered
