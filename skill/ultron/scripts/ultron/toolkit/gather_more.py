"""Keep a bounded, local continuation of full Quick reads omitted by the response limits."""

from __future__ import annotations

import json
from collections.abc import Callable

from ultron.core.discovery.url_filter import normalize_url
from ultron.core.extractors.jsonld import valid_through_expired
from ultron.infra.vendor_budget import VendorBudget
from ultron.toolkit.compact_evidence import select_evidence_response
from ultron.toolkit.dossier import role_excerpt
from ultron.toolkit.evidence_cache import gather_identity
from ultron.toolkit.gather_session import MAX_PENDING_BYTES, GatherBatch, LocalPage, local_page, row_keys
from ultron.toolkit.inspect import cache_postings, with_application_link
from ultron.toolkit.opening_comparison import comparisons
from ultron.toolkit.search import flag_memory, listed_cache_row, mark_watch_served
from ultron.toolkit.shortlist import MAX_ROWS


def blocked_by_memory(memo: str, *, new_only: bool) -> bool:
    """Apply the current profile's memory even when a dossier was read earlier in the search."""
    return memo in {"rejected", "applied"} or (new_only and memo != "new")


def remaining_limit(batch: GatherBatch, requested: int) -> int:
    """Fit the web follow-up in the same judgment file as all earlier pages."""
    slots = MAX_ROWS - batch.previous.get("returned", 0)
    if slots <= 0:
        raise ValueError(f"Judge and save the {MAX_ROWS} delivered dossiers before searching again")
    return min(requested, slots)


def evidence_rows(returned: list[dict], caches: list[dict], boards: set[str]) -> list[dict]:
    """Match each ranked dossier to its source reading while preserving attribution."""
    cache = {(row["identity_key"], row["status"], normalize_url(row["url"])): row for row in caches}
    rows = []
    for dossier in returned:
        key = (dossier["id"], dossier["status"], normalize_url(dossier["url"]))
        row = cache.get(key)
        if row is not None and dossier.get("listing_url"):
            row = {**row, "listing_url": dossier["listing_url"]}  # the credited source it was found on
            row = with_application_link(row, dossier.get("application_url") or dossier["url"], dossier["listing_url"])
        rows.append(row if row is not None else listed_cache_row(dossier, boards))
    return rows


def review_queue(ranked: list[dict], reviewed: list[dict], caches: list[dict], boards: set[str]) -> tuple[list, list]:
    """Keep the original ranking and place same-role comparisons after all its candidates."""
    seen = {row["id"] for row in ranked}
    extra = {}
    for dossier in reviewed:
        if dossier["status"] == "open" and dossier["id"] not in seen:
            extra.setdefault(dossier["id"], {k: v for k, v in dossier.items() if k not in {"snippet", "kind"}})
    alternatives = list(extra.values())
    rows = evidence_rows(ranked + alternatives, caches, boards)
    queue, evidence = ranked.copy(), rows[:len(ranked)]
    if alternatives:
        for comparison, row in comparisons(ranked, alternatives, rows):
            queue.append(comparison)
            evidence.append(row)
            if len(queue) - len(ranked) >= MAX_ROWS:
                break
    return queue, evidence


def watch_matches(returned: list[dict], candidates: list[dict]) -> list[dict]:
    """Match delivered dossiers to pending watch entries, including board aliases."""
    watched = [row for row in returned if row.get("source") == "watch" or row.get("listing_url")]
    returned_ids = {row["id"] for row in watched}
    returned_urls = {normalize_url(row.get("found_at") or row["url"]) for row in watched}
    originals = [row for row in candidates if row["source"] == "watch"
                 and (row["id"] in returned_ids or normalize_url(row["url"]) in returned_urls)]
    return originals


def _size(row: dict) -> int:
    return len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 1


def conflicting_reads(caches: list[dict], closures: list[dict]) -> set[str]:
    """Withhold both later closures and contradictory versions of a posting."""
    blocked = {key for row in closures for key in row_keys(row)}
    readings = {}
    for row in caches:
        identity = row["identity_key"]
        if row["status"] == "open":
            version = (row["job"], row.get("feed_valid_through"), bool(row.get("unverified_employer")))
            if readings.setdefault(identity, version) == version:
                continue
        elif row["status"] != "closed":
            continue
        blocked.update(row_keys({"id": identity, "url": row["url"]}))
    return blocked


def pending_text(batch: GatherBatch, ranked: list[dict], evidence: list[dict], candidates: list[dict],
                 delivered: list[dict], previous: dict[str, dict], conflicts: set[str]) -> str:
    """Bound the unused full reads by the shortlist limit and room for the original evidence."""
    slots = MAX_ROWS - batch.previous.get("returned", 0) - len(delivered)
    if not slots or len(delivered) == len(ranked):
        return ""
    seen = batch.delivered.union(conflicts, *(row_keys(row) for row in delivered))
    prior = set(batch.previous.get("identities", ()))
    space = MAX_PENDING_BYTES - sum(_size(r) for k, r in previous.items() if prior and gather_identity(k) in prior)
    returned = {row["id"] for row in delivered}
    space -= sum(_size(row) for row in evidence if row["identity_key"] in returned)
    entries = []
    for dossier, row in zip(ranked, evidence, strict=True):
        if dossier["status"] != "open" or not row["job"].get("body_text"):
            continue
        keys = row_keys(dossier)
        parent = dossier.get("compare_with", {}).get("id")
        if not seen.isdisjoint(keys) or (parent and parent not in returned):
            continue
        watch = [r["id"] for r in watch_matches([dossier], candidates)]
        entry = json.dumps({"dossier": dossier, "row": row, "watch": watch}, ensure_ascii=False)
        cost = len(entry.encode("utf-8")) + 2
        if cost > space:
            continue
        space -= cost
        seen.update(keys)
        returned.add(dossier["id"])
        entries.append(entry)
        if len(entries) >= slots:
            break
    return "[" + ",".join(entries) + "]" if entries else ""


def _eligible(profile: str, page: LocalPage) -> list[tuple[int, dict]]:
    flag_memory(profile, [item["dossier"] for item in page.entries])
    eligible = []
    visible = set(page.prior)
    for index, item in enumerate(page.entries):
        dossier = item["dossier"]
        if valid_through_expired(item["row"].get("feed_valid_through") or ""):
            continue
        if blocked_by_memory(dossier["memory"], new_only=page.new_only):
            continue
        parent = dossier.get("compare_with", {}).get("id")
        if parent and gather_identity(parent) not in visible:
            continue
        eligible.append((index, item))
        visible.add(gather_identity(dossier["id"]))
    return eligible


def _render(item: dict, profile: dict, detail: bool) -> dict:
    dossier = item["dossier"]
    if detail:
        dossier["role_excerpt"] = role_excerpt(item["row"]["job"]["body_text"], detail=True, profile=profile)
    return dossier


def more_candidates(run: dict, budget: VendorBudget | None, limit: int, *, compact: bool, detail: bool,
                    select_response: Callable[[dict], dict] | None) -> dict:
    """Deliver additional read postings in their original order without discovery or page requests."""
    slug, profile = run["profile_slug"], run["profile_snapshot"]
    with local_page(run, budget) as page:
        eligible = _eligible(slug, page)
        items = [item for _, item in eligible[:limit]]
        dossiers = [_render(item, profile, detail) for item in items]
        # Reserve the longest possible count before fitting this page in the transport.
        payload = {"profile": slug, "requests": 0, "pending_open": len(eligible),
                   "returned": len(dossiers), "dossiers": dossiers}
        evidence = [item["row"] for item in items]
        response = select_evidence_response(payload, evidence, profile, compact=compact, detail=detail,
                                            select_response=select_response)
        page.delivered = response["dossiers"]
        count = len(page.delivered)
        if items and not count:
            raise ValueError("The first remaining dossier does not fit in the response")
        response["pending_open"] = len(eligible) - count
        page.consumed = eligible[count][0] if count < len(eligible) else len(page.entries)
        cache_postings(slug, evidence[:count])
        watched = [{"id": key, "source": "watch"} for item in items[:count] for key in item["watch"]]
    mark_watch_served(slug, watched, origin="gather")
    return response
