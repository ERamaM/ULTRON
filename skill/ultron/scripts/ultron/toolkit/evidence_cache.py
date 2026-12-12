"""Reuse full posting evidence from the most recent Quick gather."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterable
from pathlib import Path

from ultron.core.extractors.jsonld import valid_through_expired
from ultron.core.models import ExtractedJob
from ultron.toolkit.dossier import posting_dossier

GATHER_EVIDENCE_SECONDS = 900


def gather_identity(identity: str) -> str:
    """Fingerprint a delivered posting identity without exposing it in discovery metadata."""
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def recent_gather_rows(path: Path, cache: dict[str, dict]) -> dict[str, dict]:
    """Read fresh, full evidence for the identities delivered by gather."""
    try:
        if not 0 <= time.time() - path.stat().st_mtime < GATHER_EVIDENCE_SECONDS:
            return {}
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        # A follow-up must not renew old evidence simply by writing new coverage totals.
        if "gathered_at" in snapshot and not 0 <= time.time() - snapshot["gathered_at"] < GATHER_EVIDENCE_SECONDS:
            return {}
        delivered = set(snapshot["open_identities"])
        initial = snapshot.get("initial_evidence")
        if initial and 0 <= time.time() - initial["at"] < GATHER_EVIDENCE_SECONDS:
            delivered.update(initial["ids"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError, AttributeError):
        return {}
    return {row["url"]: row for identity, row in cache.items()
            if row.get("status") == "open" and row.get("url") and row.get("job", {}).get("body_text")
            and gather_identity(identity) in delivered
            and not valid_through_expired(row.get("feed_valid_through") or "")}


def confirmed_closures(dossiers: Iterable[dict], recent: dict[str, dict]) -> list[dict]:
    """Invalidate previously open evidence when a subsequent read confirms closure."""
    closed = []
    for dossier in dossiers:
        if dossier["status"] != "closed":
            continue
        previous = recent.get(dossier["url"]) or recent.get(dossier.get("found_at", ""))
        if previous:
            closed.append({**previous, "status": "closed"})
    return closed


def cached_detail(targets: list[tuple[str, str]], available: dict[str, dict], profile: dict) -> tuple[list, list]:
    """Render detail for exact cached URLs and return the remaining inspection targets."""
    dossiers, pending = [], []
    for url, company in targets:
        row = available.get(url)
        if row is None:
            pending.append((url, company))
            continue
        try:
            job = ExtractedJob.model_validate(row["job"])
        except ValueError:
            pending.append((url, company))
            continue
        dossier = posting_dossier(job, row["identity_key"], "open", detail=True, profile=profile)
        dossier["url"] = url
        if job.apply_url != url:
            dossier["apply_url"] = job.apply_url
        if row.get("source_key"):
            dossier["board"] = row["source_key"]
        if row.get("unverified_employer") is True:
            dossier["unverified_employer"] = True
        if row.get("listing_url"):
            dossier["listing_url"] = row["listing_url"]
        dossier["via"] = "gather_cache"
        dossiers.append(dossier)
    return dossiers, pending
