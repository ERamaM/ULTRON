"""Bind local pages, a web-only follow-up and combined coverage to a fresh Quick search."""

from __future__ import annotations

import json
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

from ultron.core.discovery.url_filter import normalize_url
from ultron.core.job_identity import canonical_job_identity
from ultron.core.web_search.models import WebSearchResult
from ultron.core.web_search.query_builder import MAX_FOLLOW_UP, MAX_QUERIES
from ultron.infra import home
from ultron.infra.file_lock import open_file_lock
from ultron.infra.fs import atomic_write_text, is_link
from ultron.infra.vendor_budget import VendorBudget
from ultron.storage import runs
from ultron.toolkit.evidence_cache import GATHER_EVIDENCE_SECONDS, gather_identity
from ultron.toolkit.posting_cache import COMPACT_BYTES

CACHE_DIR = "toolkit"
MAX_PENDING_BYTES = COMPACT_BYTES // 2
MAX_SNAPSHOT_BYTES = 1_000_000
_INACTIVE = "A follow-up requires a recent, unused gather for this profile in the same search."


def gather_metadata_path(profile_slug: str) -> Path:
    """Return the profile's bounded snapshot of its latest Quick discovery."""
    return home.ultron_home() / CACHE_DIR / profile_slug / runs.GATHER_META_FILE


_PENDING = "gather_pending.json"
_NO_PAGE = "More results require a recent gather for this profile in the same search, before new reads or saving."


@contextmanager
def _locked(profile_slug: str) -> Iterator[Path]:
    path = gather_metadata_path(profile_slug)
    lock = path.with_name("gather.lock")
    if any(is_link(entry) for entry in (path.parent.parent, path.parent, path, lock, path.with_name(_PENDING))):
        raise ValueError("Quick evidence paths must not be links")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_file_lock(lock, exclusive=True)):
        yield path


def discard_pending(profile_slug: str, *, end_search: bool = False, persist: Callable[[], None] | None = None) -> None:
    """A fresh inspection could supersede a withheld read, even when it leaves no cache row."""
    with _locked(profile_slug) as path:
        path.with_name(_PENDING).unlink(missing_ok=True)
        if end_search:
            path.unlink(missing_ok=True)
        if persist:
            persist()


def _fingerprint(value: dict) -> str:
    return gather_identity(json.dumps(value, sort_keys=True, default=str))


def _phrases(values: list[str]) -> set[str]:
    return {gather_identity(" ".join(unicodedata.normalize("NFKC", q).casefold().split())) for q in values}


def row_keys(row: dict) -> set[str]:
    """Identify a posting and its original links without storing the URLs in search metadata."""
    keys = {gather_identity(row["id"])} if row.get("id") else set()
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
        if ("follow_up_context" in saved or "page" in saved) and saved.pop("checksum", None) != _fingerprint(saved):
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
    ticket: str = ""

    def shown(self, row: dict) -> bool:
        """Check a posting and its original listing, both before and after redirects."""
        return bool(self.delivered and not self.delivered.isdisjoint(row_keys(row)))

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
    with _locked(run["profile_slug"]) as path:
        if batch.previous:
            if _snapshot(path) != {**batch.previous, "follow_up_context": batch.context}:
                raise ValueError(_INACTIVE)
            batch.previous.pop("page", None)
            batch.previous["web_search"]["follow_up_capacity"] = 0
            atomic_write_text(path, json.dumps(batch.previous, ensure_ascii=False))
        else:
            path.unlink(missing_ok=True)
            batch.context["scope"] = _fingerprint({"run": run, "budget": budget.session_marker()})
        # A concurrent inspection or gather can supersede an in-flight batch without holding a lock over HTTP.
        batch.ticket = uuid.uuid4().hex
        atomic_write_text(path.with_name(_PENDING), json.dumps(batch.ticket))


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


def _store(path: Path, snapshot: dict) -> None:
    if "page" in snapshot or "follow_up_context" in snapshot:
        snapshot["checksum"] = _fingerprint(snapshot)
    atomic_write_text(path, json.dumps(snapshot, ensure_ascii=False))


@dataclass(slots=True)
class LocalPage:
    """An ordered batch of unserved evidence held under the gather lock."""

    entries: list[dict]
    new_only: bool
    prior: set[str]
    delivered: list[dict] = field(default_factory=list)
    consumed: int = 0
    aliases: set[str] = field(default_factory=set)


def _pending(path: Path, page: dict) -> list:
    if not page["digest"]:
        return []
    with path.open("rb") as stream:
        raw = stream.read(MAX_PENDING_BYTES + 1)
    if len(raw) > MAX_PENDING_BYTES or gather_identity(raw.decode("utf-8")) != page["digest"]:
        raise ValueError(_NO_PAGE)
    return json.loads(raw)[page["cursor"]:]


def _advance(path: Path, saved: dict, result: LocalPage) -> None:
    page = saved["page"]
    ids = [gather_identity(row["id"]) for row in result.delivered]
    saved["identities"].extend(ids)
    saved["open_identities"].extend(ids)
    saved["returned"] += len(ids)
    if context := saved.get("follow_up_context"):
        context["delivered"] = sorted(set(context["delivered"]).union(
            result.aliases, *(row_keys(row) for row in result.delivered)))
    page["cursor"] += result.consumed
    if result.consumed == len(result.entries):
        page["digest"] = ""
    _store(path, saved)  # Keep the original clock even after reading several local pages.
    if not page["digest"]:
        path.with_name(_PENDING).unlink(missing_ok=True)


@contextmanager
def local_page(run: dict, budget: VendorBudget | None) -> Iterator[LocalPage]:
    """Consume only the selected prefix under the original evidence clock and session."""
    marker = budget.to_dict().get("session_marker") if budget else None
    with _locked(run["profile_slug"]) as path:
        saved = _snapshot(path)
        scope = _fingerprint({"run": run, "budget": marker})
        page = saved.get("page")
        if not marker or not isinstance(page, dict) or page.get("scope") != scope:
            raise ValueError(_NO_PAGE)
        try:
            if not 0 <= time.time() - saved["gathered_at"] < GATHER_EVIDENCE_SECONDS:
                raise ValueError(_NO_PAGE)
            result = LocalPage(_pending(path.with_name(_PENDING), page), page["new_only"], set(saved["identities"]))
        except (OSError, KeyError, TypeError, RecursionError, ValueError) as exc:
            raise ValueError(_NO_PAGE) from exc
        yield result
        if result.consumed:
            _advance(path, saved, result)


def _check_ticket(path: Path, batch: GatherBatch) -> None:
    # Another inspection deletes the ticket, while a new gather replaces it. Both supersede this batch.
    with suppress(FileNotFoundError), path.with_name(_PENDING).open("rb") as stream:
        if stream.read(35) == json.dumps(batch.ticket).encode() and batch.ticket:
            return
    raise ValueError("This gather was superseded by another action for this profile")


def _batch_metadata(path: Path, batch: GatherBatch, snapshot: dict, delivered: list[dict],
                    web: WebSearchResult, usable: Iterable[str], pending: str) -> dict:
    _check_ticket(path, batch)
    context = batch.context
    context.setdefault("urls", []).extend(gather_identity(normalize_url(hit.url)) for hit in web.hits)
    context.setdefault("usable", []).extend(map(gather_identity, usable))
    if batch.previous:
        if _snapshot(path) != batch.previous:
            raise ValueError(_INACTIVE)
        snapshot = _combine(batch, snapshot)
    else:
        context["queries"].extend(sorted(_phrases(batch.extra_queries)))
        context["delivered"] = sorted(batch.delivered.union(*(row_keys(row) for row in delivered)))
        snapshot.update(gathered_at=time.time(), follow_up_context=context)
    snapshot["page"] = {
        "scope": context["scope"], "new_only": batch.new_only,
        "digest": gather_identity(pending) if pending else "", "cursor": 0,
    }
    return snapshot


def save_gather_metadata(profile_slug: str, payload: dict, delivered: list[dict], *,
                         batch: GatherBatch | None = None, web: WebSearchResult | None = None,
                         usable: Iterable[str] = (), pending: str = "", persist: Callable[[], None] | None = None) -> None:
    """Save coverage for both batches without storing raw search strings or URLs."""
    with _locked(profile_slug) as path:
        snapshot = {key: payload[key] for key in ("web_search", "sources", "inspected")}
        snapshot["returned"] = len(delivered)
        snapshot["identities"] = [gather_identity(row["id"]) for row in delivered]
        snapshot["open_identities"] = [gather_identity(row["id"]) for row in delivered if row.get("status") == "open"]
        if batch is not None and web is not None:
            snapshot = _batch_metadata(path, batch, snapshot, delivered, web, usable, pending)
        if persist:
            persist()
        if pending:
            atomic_write_text(path.with_name(_PENDING), pending)
        else:
            path.with_name(_PENDING).unlink(missing_ok=True)
        _store(path, snapshot)


def claim_gather_metadata(profile_slug: str, target: Path, identities: Iterable[str]) -> None:
    """Associate the latest gather with at most one shortlist containing a delivered dossier."""
    try:
        with _locked(profile_slug) as path:
            path.with_name(_PENDING).unlink(missing_ok=True)
            path.replace(target)
    except FileNotFoundError:
        return
    try:
        snapshot = json.loads(target.read_text(encoding="utf-8"))
        delivered = set(snapshot.pop("identities"))
        snapshot.pop("open_identities", None)
        snapshot.pop("follow_up_context", None)
        snapshot.pop("page", None)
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
