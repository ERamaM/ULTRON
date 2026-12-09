"""Helpers shared by the sweep and scout ``finalize``: candidates, discards, identities and seed yields."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.job_identity import final_row_identity
from ultron.core.models import CandidateUrl, DiscardRecord, ExtractedJob, FinalRow
from ultron.stages.candidates import WEB_ADAPTIVE_PASS
from ultron.stages.discover import SEED_ATTEMPTS_FILE
from ultron.storage import runs

TOP_N = 5


def build_next_actions(run_id: str, profile_slug: str, *, mode: str) -> list[dict]:
    """Describe the available follow-up actions for a finalized search."""
    actions = [
        {"id": "web_viewer", "command": f"ultron export web --run {run_id} --profile {profile_slug}",
         "editable_flag": "--editable"},
        {"id": "export_xlsx", "command": f"ultron export xlsx --run {run_id}"},
        {"id": "export_html", "command": f"ultron export html --run {run_id}"},
        {"id": "tailor_cv", "commands": ["ultron cv audit", "ultron cv build-docx"]},
        {"id": "cover_letter", "commands": ["ultron cover-letter prepare", "ultron cover-letter build-docx"]},
    ]
    if mode == "scout":
        actions.append({"id": "full_sweep", "presets": ["balanced", "deep"], "profile": profile_slug})
    return actions


def scout_coverage(out_dir: Path, preset: str, judged: int) -> dict:
    """Read a scout run's discovery snapshot and preserve coverage for older saved runs."""
    try:
        meta = json.loads((out_dir / runs.GATHER_META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    meta = meta if isinstance(meta, dict) else {}
    sources = meta.get("sources", {})
    inspected = meta.get("inspected", {})
    feeds = [value for key, value in sources.items() if key not in {"watch", "boards"}]
    return {
        "mode": "scout", "preset": preset, "web_search": meta.get("web_search"),
        "boards": sources.get("boards"),
        "feeds_checked": sum(feed.get("status") in {"ok", "cached", "failed"} for feed in feeds),
        "feeds_matched": sum(int(feed.get("results", 0)) for feed in feeds),
        "dossiers_opened": max(judged, int(inspected.get("open", 0))),
        "skipped_memory": int(inspected.get("skipped_memory", 0)), "judged": judged,
    }


def candidate_of(raw: dict | None, job: ExtractedJob) -> CandidateUrl:
    """The candidate a posting came from, or a minimal one built from the job when it is missing or invalid."""
    try:
        return CandidateUrl.model_validate(raw or {})
    except ValidationError:
        return CandidateUrl(
            query_id="", query="", source_url=job.apply_url, normalized_url=job.apply_url, domain=job.domain or ""
        )


def discard_record(job: ExtractedJob, reason: str, detail: str = "") -> DiscardRecord:
    """A discard record for ``job``."""
    return DiscardRecord(
        apply_url=job.apply_url, reason=reason, detail=detail, title=job.title, company=job.company,
        location=job.location, remote_text=job.remote_text,
    )


def row_identity(row: FinalRow) -> str:
    """The canonical identity key of a final row."""
    return final_row_identity(row).identity_key


def seed_kept(out_dir: Path, rows: list[FinalRow]) -> dict[str, int] | None:
    """Kept postings per seed this run queried (``None`` when ``discover ats`` recorded no attempts).

    Only ``keep`` rows count: an unsure row is not evidence that the board has matching roles, so it does not
    put the board on the watchlist.
    """
    path = out_dir / SEED_ATTEMPTS_FILE
    if not path.exists():
        return None
    kept = {str(r.get("seed_key") or ""): 0 for r in runs.read_jsonl(path) if isinstance(r, dict)}
    kept.pop("", None)
    for row in rows:
        key = row_board_key(row)
        if key in kept and row.evaluation_verdict == "keep":
            kept[key] += 1
    return kept


def row_board_key(row: FinalRow) -> str:
    """The ``vendor:board`` seed key a kept row credits: its ATS source, or the ATS board of its URL.

    An agent find keeps its web-search provenance, so its board comes from the posting URL; this way a board
    whose posting the agent found and kept still earns the keep that puts it on the watchlist.
    """
    vendor, sep, board = str(row.source_key or "").partition(":")
    if row.source_type == "ats_api" and sep:
        return ":".join(seed_identity(vendor, board))
    seed = extract_seed_from_url(row.apply_url, row.company)
    return ":".join(seed_identity(seed.ats, seed.board_identifier)) if seed is not None else ""


def web_query_hits(candidates) -> dict[str, dict]:
    """Count candidate rows per search query; ``adaptive`` marks a query the agent added beyond the plan.

    Finalize passes the run's added candidates (``candidates.jsonl``), so a query that added a candidate fetch
    never read, or one whose posting another source also found, still counts as a query with hits.
    """
    hits: dict[str, dict] = {}
    for candidate in candidates:
        query = str(candidate.get("query") or "").strip() if isinstance(candidate, dict) else ""
        if not query:
            continue
        entry = hits.setdefault(query, {"query_id": str(candidate.get("query_id") or ""), "query": query,
                                        "hits": 0, "adaptive": False})
        entry["hits"] += 1
        entry["adaptive"] = entry["adaptive"] or candidate.get("search_pass") == WEB_ADAPTIVE_PASS
    return hits
