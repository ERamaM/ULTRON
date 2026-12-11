"""Recover demand for older runs from verified postings and their saved origin evidence."""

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

BOARD_REPORT_FILE = "board_report.jsonl"
DEMAND_BOARDS_FILE = "demand_boards.jsonl"
_REPORT_STAGES = {"discover_ats", "fetch"}
_FEED_STAGES = {"discover_feeds", *_REPORT_STAGES}
_CANDIDATE_URL_FIELDS = ("normalized_url", "listing_url", "application_url")


def _url_board_key(url: str) -> str:
    if not url or is_blocked_source(url):
        return ""
    seed = extract_seed_from_url(url, "")
    return ":".join(seed_identity(seed.ats, seed.board_identifier)) if seed is not None else ""


def _ats_identity(row: dict) -> tuple[str, str] | None:
    if row.get("source_type") != "ats_api" or row.get("unverified_employer") is not False:
        return None
    vendor, _, board = str(row.get("source_key") or "").partition(":")
    url = str(row.get("source_url") or "")
    if not (vendor and board):
        return None
    ownership = ":".join(seed_identity(vendor, board))
    return (ownership, candidate_identity(row)) if _url_board_key(url) == ownership else None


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
    if lead is None:
        return None
    board = ":".join(seed_identity(lead.ats, lead.board))
    if _url_board_key(apply_url) != board:
        return None
    identity = candidate_identity(candidate)
    if posting.get("identity_key") != identity or candidate_identity({"source_url": apply_url}) != identity:
        return None
    return board, identity


def recover_legacy_feed_demand(out_dir: Path, run: dict, candidates: list[dict]) -> frozenset[str]:
    """Recover boards whose successfully fetched feed candidate became a verified ATS candidate before snapshots.

    The posting snapshot and candidate must carry the same job identity and exact board. An existing demand
    snapshot, even empty, is authoritative. The next discovery writes recovered boards through its usual path.
    """
    if (out_dir / DEMAND_BOARDS_FILE).exists() or not _FEED_STAGES <= set(run.get("stages_done") or ()):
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


def _reported_demand_keys(rows: list[dict]) -> frozenset[str]:
    return frozenset(
        row["seed_key"] for row in rows
        if row.get("group") == "demand"
        and not row.get("skipped")
        and type(matched := row.get("matched")) is int and matched > 0
        and isinstance(row.get("seed_key"), str)
    )


def _verified_family_posting(row: dict, titles: RoleFamilyTitles) -> tuple[str, str] | None:
    candidate, job = row.get("candidate"), row.get("job")
    if not isinstance(candidate, dict) or not isinstance(job, dict):
        return None
    key = _ats_identity(candidate)
    if key is None or row.get("identity_key") != key[1]:
        return None
    if not titles.matches(candidate_title(candidate)) or not titles.matches(str(job.get("title") or "")):
        return None
    apply_url = str(job.get("apply_url") or "")
    if _url_board_key(apply_url) != key[0] or candidate_identity({"source_url": apply_url}) != key[1]:
        return None
    return key


def legacy_report_demand_snapshot(out_dir: Path, run: dict, candidates: list[dict]) -> frozenset[str]:
    """Recover a demand snapshot when an old board report contributes newly provable board keys.

    A report row records the prior selection group. Require a role-family posting fetched from that exact
    confirmed ATS board and still present in the run's candidate set. The migration infers no feed origin and
    stores current ordinary demand alongside the recovered keys. Any existing snapshot is authoritative.
    """
    if (out_dir / DEMAND_BOARDS_FILE).exists() or not _REPORT_STAGES <= set(run.get("stages_done") or ()):
        return frozenset()
    profile = run.get("profile_snapshot")
    if not isinstance(profile, dict) or not profile:
        return frozenset()
    try:
        reported = _reported_demand_keys(runs.read_jsonl_skipping_damaged(out_dir / BOARD_REPORT_FILE))
        if not reported:
            return frozenset()
        titles = RoleFamilyTitles.from_profile(profile)
        ordinary = demand_board_keys(candidates, titles)
        missing = reported - ordinary
        confirmed = {
            key for candidate in candidates
            if (key := _ats_identity(candidate)) is not None
            and key[0] in missing and titles.matches(candidate_title(candidate))
        }
        if not confirmed:
            return frozenset()
        postings = runs.read_jsonl_skipping_damaged(out_dir / "postings.jsonl")
    except OSError:
        return frozenset()
    recovered = frozenset(key[0] for row in postings if (key := _verified_family_posting(row, titles)) in confirmed)
    return ordinary | recovered if recovered else frozenset()


def save_demand_boards(out_dir: Path, boards: frozenset[str]) -> None:
    """Atomically persist this run's demand board keys in selection-independent order."""
    runs.write_jsonl(out_dir / DEMAND_BOARDS_FILE, [{"board": key} for key in sorted(boards)])
