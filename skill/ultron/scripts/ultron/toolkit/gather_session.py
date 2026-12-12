"""Bind one web-only follow-up and combined coverage to a fresh Quick search."""

from __future__ import annotations

import json
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ultron.core.discovery.url_filter import normalize_url
from ultron.core.job_identity import canonical_job_identity
from ultron.core.web_search.models import WebSearchResult
from ultron.core.web_search.query_builder import MAX_FOLLOW_UP, MAX_QUERIES
from ultron.infra import home
from ultron.infra.fs import atomic_write_text, is_link
from ultron.infra.vendor_budget import VendorBudget
from ultron.storage import runs
from ultron.toolkit.evidence_cache import GATHER_EVIDENCE_SECONDS, gather_identity

CACHE_DIR = "toolkit"
MAX_SNAPSHOT_BYTES = 1_000_000
_INACTIVE = "A follow-up requires a recent, unused gather for this profile in the same search."


def gather_metadata_path(profile_slug: str) -> Path:
    """Return the profile's bounded snapshot of its latest Quick discovery."""
    return home.ultron_home() / CACHE_DIR / profile_slug / runs.GATHER_META_FILE


def _fingerprint(value: dict) -> str:
    return gather_identity(json.dumps(value, sort_keys=True, default=str))


def _phrases(values: list[str]) -> set[str]:
    return {gather_identity(" ".join(unicodedata.normalize("NFKC", q).casefold().split())) for q in values}


def _row_keys(row: dict) -> set[str]:
    keys = {gather_identity(row["id"])}
    # A company fallback credits a listing that led to a board, not necessarily this specific job.
    for field_name in ("url", "found_at", "application_url"):
        if field_name == "found_at" and row.get("via") == "company_of_listing":
            continue
        if url := row.get(field_name):
            keys.add(gather_identity(normalize_url(url)))
            keys.add(gather_identity(canonical_job_identity(url).identity_key))
    return keys


def _snapshot(path: Path) -> dict:
    try:
        if is_link(path) or not 0 <= time.time() - path.stat().st_mtime < GATHER_EVIDENCE_SECONDS:
            return {}
        with path.open("rb") as stream:
            raw = stream.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            return {}
        saved = json.loads(raw)
        if not isinstance(saved, dict):
            return {}
        if "follow_up_context" in saved and saved.pop("checksum", None) != _fingerprint(saved):
            return {}
        return saved
    except (OSError, ValueError, RecursionError, TypeError):
        return {}


@dataclass(slots=True)
class GatherBatch:
    """Private search context and fingerprints of postings already shown to the agent."""

    new_only: bool
    context: dict
    previous: dict = field(default_factory=dict)
    delivered: set[str] = field(default_factory=set)
    extra_queries: list[str] = field(default_factory=list)

    def shown(self, row: dict) -> bool:
        """Check a posting and its original listing, both before and after redirects."""
        return bool(self.delivered and not self.delivered.isdisjoint(_row_keys(row)))

    def skip_identity(self, key: str) -> bool:
        """Skip a resolved posting already included in the first response."""
        return bool(self.delivered and gather_identity(key) in self.delivered)


def _prior_context(saved: dict, scope: str, queries: list[str]) -> dict:
    context = saved.pop("follow_up_context", None)
    if not isinstance(context, dict) or context.get("scope") != scope:
        raise ValueError(_INACTIVE)
    try:
        if not 0 <= time.time() - saved["gathered_at"] < GATHER_EVIDENCE_SECONDS:
            raise ValueError(_INACTIVE)
        if saved["web_search"]["status"] == "disabled":
            raise ValueError(_INACTIVE)
        if not _phrases(queries).isdisjoint(context["queries"]):
            raise ValueError("use new follow-up phrases, distinct from the original queries")
        if len(queries) > saved["web_search"]["follow_up_capacity"]:
            raise ValueError("follow-up would exceed 40 web queries")
    except (KeyError, TypeError) as exc:
        raise ValueError(_INACTIVE) from exc
    return context


def plan_batch(run: dict, budget: VendorBudget | None, queries: list[str], *,
                 follow_up: bool, new_only: bool) -> GatherBatch:
    """Reject missing or incompatible sessions before even starting a local provider."""
    path = gather_metadata_path(run["profile_slug"])
    if not follow_up:
        return GatherBatch(new_only, {"queries": sorted(_phrases(queries)), "new_only": new_only})
    marker = budget.to_dict().get("session_marker") if budget is not None else None
    if not marker:
        raise ValueError(_INACTIVE)
    saved = _snapshot(path)
    context = _prior_context(saved, _fingerprint({"run": run, "budget": marker}), queries)
    return GatherBatch(new_only or context["new_only"], context, saved, set(context["delivered"]))


def begin_batch(run: dict, budget: VendorBudget, batch: GatherBatch) -> None:
    """Reserve the follow-up only after the provider gate passes, before making search requests."""
    path = gather_metadata_path(run["profile_slug"])
    if not batch.previous:
        path.unlink(missing_ok=True)
        batch.context["scope"] = _fingerprint({"run": run, "budget": budget.session_marker()})
        return
    if _snapshot(path) != {**batch.previous, "follow_up_context": batch.context}:
        raise ValueError(_INACTIVE)
    batch.previous["web_search"]["follow_up_capacity"] = 0
    atomic_write_text(path, json.dumps(batch.previous, ensure_ascii=False))


def web_coverage(web: WebSearchResult, docker: dict, batch: GatherBatch, usable: list[str], repeated: int) -> dict:
    """Count all provider queries and report the remaining allowance for one web follow-up."""
    metadata = {**web.metadata(), **docker}
    metadata["queries_run"] += len(batch.extra_queries)
    metadata["provider"] = metadata.pop("provider_used")
    metadata["unique_urls"] = metadata.pop("unique_hits")
    metadata["usable_candidates"] = len(set(usable))
    remaining = max(0, MAX_QUERIES - metadata["queries_run"])
    metadata["follow_up_capacity"] = 0
    if batch.previous:
        metadata.update(follow_up=True, already_delivered=repeated)
    elif web.status != "disabled":
        metadata["follow_up_capacity"] = min(MAX_FOLLOW_UP, remaining)
    metadata["fallback_to_agent_web_search"] = web.status != "disabled" and not usable
    return metadata


def _combined_web(before: dict, after: dict, context: dict) -> dict:
    merged = dict(before)
    for count in ("raw_hits", "queries_run"):
        merged[count] += after[count]
    merged["unique_urls"] = len(set(context["urls"]))
    merged["usable_candidates"] = len(set(context["usable"]))
    merged["fallback_to_agent_web_search"] = not merged["usable_candidates"]
    if before["provider"] != after["provider"]:
        merged["provider"] = after["provider"] if before["status"] == "disabled" else "multi"
    if before["status"] != "ok":
        merged["status"] = after["status"]
    merged["follow_up_summary"] = after
    return merged


def _combine(batch: GatherBatch, snapshot: dict) -> dict:
    old = batch.previous
    inspected = {key: value + snapshot["inspected"].get(key, 0) for key, value in old["inspected"].items()}
    return {
        "web_search": _combined_web(old["web_search"], snapshot["web_search"], batch.context),
        "sources": old["sources"], "inspected": inspected,
        "returned": old["returned"] + snapshot["returned"],
        "identities": old["identities"] + snapshot["identities"],
        "open_identities": snapshot["open_identities"], "gathered_at": time.time(),
        "initial_evidence": {"at": old["gathered_at"], "ids": old["open_identities"]},
    }


def save_gather_metadata(profile_slug: str, payload: dict, delivered: list[dict], *,
                         batch: GatherBatch | None = None, web: WebSearchResult | None = None,
                         usable: Iterable[str] = ()) -> None:
    """Save coverage for both batches without storing raw search strings or URLs."""
    path = gather_metadata_path(profile_slug)
    snapshot = {key: payload[key] for key in ("web_search", "sources", "inspected")}
    snapshot["returned"] = len(delivered)
    snapshot["identities"] = [gather_identity(row["id"]) for row in delivered]
    snapshot["open_identities"] = [gather_identity(row["id"]) for row in delivered if row.get("status") == "open"]
    if batch is not None and web is not None:
        context = batch.context
        context.setdefault("urls", []).extend(gather_identity(normalize_url(hit.url)) for hit in web.hits)
        context.setdefault("usable", []).extend(map(gather_identity, usable))
        if batch.previous:
            if _snapshot(path) != batch.previous:
                return  # A newer gather or a save already replaced the session.
            snapshot = _combine(batch, snapshot)
        else:
            context["queries"].extend(sorted(_phrases(batch.extra_queries)))
            context["delivered"] = sorted({key for row in delivered for key in _row_keys(row)})
            snapshot.update(gathered_at=time.time(), follow_up_context=context)
            # Detect torn or edited session data before making any more requests.
            snapshot["checksum"] = _fingerprint(snapshot)
    atomic_write_text(path, json.dumps(snapshot, ensure_ascii=False))


def claim_gather_metadata(profile_slug: str, target: Path, identities: Iterable[str]) -> None:
    """Associate the latest gather with at most one shortlist containing a delivered dossier."""
    try:
        gather_metadata_path(profile_slug).replace(target)
    except FileNotFoundError:
        return
    try:
        snapshot = json.loads(target.read_text(encoding="utf-8"))
        delivered = set(snapshot.pop("identities"))
        snapshot.pop("open_identities", None)
        snapshot.pop("follow_up_context", None)
        snapshot.pop("checksum", None)
        snapshot.pop("gathered_at", None)
        snapshot.pop("initial_evidence", None)
    except (ValueError, TypeError, AttributeError, KeyError):
        target.unlink()
        return
    if delivered.isdisjoint(map(gather_identity, identities)):
        target.unlink()
        return
    atomic_write_text(target, json.dumps(snapshot, ensure_ascii=False))
