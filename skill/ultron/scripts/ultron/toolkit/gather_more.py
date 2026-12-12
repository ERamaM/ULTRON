"""Keep a bounded, local continuation of full Quick reads omitted by the response limits."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import chain

from ultron.core.discovery.url_filter import normalize_url
from ultron.core.extractors.jsonld import valid_through_expired
from ultron.infra.vendor_budget import VendorBudget
from ultron.toolkit.compact_evidence import select_evidence_response
from ultron.toolkit.dossier import role_excerpt
from ultron.toolkit.evidence_cache import gather_identity, recent_gather_rows
from ultron.toolkit.gather_session import (
    MAX_PENDING_BYTES,
    GatherBatch,
    LocalPage,
    gather_metadata_path,
    local_page,
    row_keys,
)
from ultron.toolkit.inspect import cache_postings, cached_postings, merge_cached_posting, with_application_link
from ultron.toolkit.opening_comparison import comparisons, requisition_aliases
from ultron.toolkit.search import SourceDiscovery, flag_memory, listed_cache_row, mark_watch_served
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


def _version(row: dict) -> tuple:
    return (row.get("job"), row.get("feed_valid_through"), bool(row.get("unverified_employer")),
            row.get("provider_job_key"), row.get("source_type"), row.get("source_key"))


def _stamp(row: dict) -> str:
    return gather_identity(json.dumps(_version(row), ensure_ascii=False, sort_keys=True))


def conflicting_reads(caches: Iterable[dict], closures: list[dict]) -> set[str]:
    """Withhold both later closures and contradictory versions of a posting."""
    blocked = {key for row in closures for key in row_keys(row)}
    readings = {}
    for row in caches:
        identity = row["identity_key"]
        if row["status"] == "open":
            version = _version(row)
            if readings.setdefault(identity, version) == version:
                continue
        elif row["status"] != "closed":
            continue
        blocked.update(row_keys({"id": identity, "url": row["url"]}))
    return blocked


@dataclass(slots=True)
class ReviewPool:
    """Bind the displayed dossiers and any local continuation to the same set of readings."""

    sources: SourceDiscovery
    caches: list[dict]
    previous: dict[str, dict]
    aliases: dict[str, tuple[dict, ...]] = field(init=False)

    def __post_init__(self) -> None:
        self.aliases = requisition_aliases([self._merged(r) for r in self.caches], self.previous)

    def display(self, dossier: dict) -> dict:
        """Keep the original employer warning visible without displaying the source's search snippet."""
        row = {k: v for k, v in dossier.items() if k not in {"snippet", "kind"}}
        if self.previous.get(row["id"], {}).get("unverified_employer"):
            row["unverified_employer"] = True
        return row

    def allowed(self, profile: str, dossiers: list[dict], batch: GatherBatch) -> list[dict]:
        """Respect earlier decisions for other publications of a verified requisition."""
        if not self.aliases:
            return dossiers
        groups = {id(group): group for d in dossiers if (group := self.aliases.get(d["id"]))}
        peers = {p["id"]: p.copy() for group in groups.values() for p in group}
        flag_memory(profile, list(peers.values()))
        blocked = {key for key, row in peers.items()
                   if blocked_by_memory(row["memory"], new_only=batch.new_only) or batch.shown(row)}
        excluded = {p["id"] for group in groups.values() if any(q["id"] in blocked for q in group) for p in group}
        return [d for d in dossiers if d["id"] not in excluded]

    def _extra(self, reviewed: list[dict], ranked: list[dict], included: dict[str, dict],
               seen: set[str], conflicts: set[str]) -> Iterator[tuple[dict, dict]]:
        parents = [d for d in ranked if d["id"] in included and conflicts.isdisjoint(row_keys(d))]
        if not parents:
            return
        outside = {d["id"] for d in ranked}
        extra = {}
        for d in reviewed:
            if d["status"] == "open" and d["id"] not in outside and seen.isdisjoint(row_keys(d)):
                extra.setdefault(d["id"], self.display(d))
        if not extra:
            return
        alternatives = list(extra.values())
        evidence = [included[d["id"]] for d in parents]
        evidence.extend(self._merged(r) for r in evidence_rows(alternatives, self.caches, self.sources.boards))
        yield from comparisons(parents, alternatives, evidence)

    def _merged(self, row: dict) -> dict:
        return merge_cached_posting(row, self.previous.get(row["identity_key"]))

    def _entry(self, dossier: dict, row: dict, included: dict[str, dict]) -> str:
        current = dossier["id"]
        watch = [r["id"] for r in watch_matches([dossier], self.sources.dossiers)]
        item = {"dossier": dossier, "row": row, "watch": watch}
        guards = list(self.aliases.get(current, ()))
        if parent := dossier.get("compare_with", {}).get("id"):
            original = included[parent]
            guards.append({"id": parent, "url": original["url"]})
            guards.extend(self.aliases.get(parent, ()))
            item["stamp"] = _stamp(original)
        if guards:
            item["guards"] = [{"id": d["id"], "url": d["url"]} for d in guards if d["id"] != current]
        return json.dumps(item, ensure_ascii=False)

    def reserve(self, batch: GatherBatch, ranked: list[dict], reviewed: list[dict],
                delivered: list[dict], closures: list[dict]) -> tuple[list[dict], str]:
        """Keep ordinary evidence first, then compare only as many alternatives as fit."""
        evidence = evidence_rows(ranked, self.caches, self.sources.boards)
        returned = {row["id"] for row in delivered}
        selected = [r for r in evidence if r["identity_key"] in returned]
        for identity in returned:
            for alias in self.aliases.get(identity, ()):
                batch.delivered.update(row_keys(alias))
        slots = MAX_ROWS - batch.previous.get("returned", 0) - len(delivered)
        if slots <= 0 or len(reviewed) <= len(delivered):
            return selected, ""
        # Compaction keeps the merged version, including old full text behind a fresh listed row.
        included = {r["identity_key"]: self._merged(r) for r in selected}
        prior = set(batch.previous.get("identities", ()))
        used = sum(_size(r) for k, r in self.previous.items() if prior and gather_identity(k) in prior)
        space = MAX_PENDING_BYTES - used - sum(map(_size, included.values()))
        if space <= 0:
            return selected, ""
        feed = (item.cache for item in self.sources.listings)
        conflicts = conflicting_reads(chain(self.caches, feed), closures)
        seen = batch.delivered.union(conflicts, *(row_keys(row) for row in delivered))
        ordinary = zip(ranked, evidence, strict=True)
        extra = self._extra(reviewed, ranked, included, seen, conflicts)
        return selected, self._encode(chain(ordinary, extra), included, seen, slots, space)

    def _encode(self, choices: Iterable[tuple[dict, dict]], included: dict[str, dict], seen: set[str],
                slots: int, space: int) -> str:
        entries = []
        for dossier, row in choices:
            if dossier["status"] != "open" or not row["job"].get("body_text"):
                continue
            keys = row_keys(dossier)
            if not seen.isdisjoint(keys):
                continue
            merged = self._merged(row)
            entry = self._entry(dossier, merged, included)
            cost = len(entry.encode("utf-8")) + 2
            if cost > space:
                continue
            space -= cost
            seen.update(keys)
            included[dossier["id"]] = merged
            entries.append(entry)
            if len(entries) >= slots:
                break
        return "[" + ",".join(entries) + "]" if entries else ""


def _parents(profile: str, page: LocalPage, keys: set[str]) -> dict[str, str]:
    if not keys:
        return {}
    recent = recent_gather_rows(gather_metadata_path(profile), cached_postings(profile))
    return {row["identity_key"]: _stamp(row) for row in recent.values()
            if row["identity_key"] in keys and gather_identity(row["identity_key"]) in page.prior}


def _eligible(profile: str, page: LocalPage) -> list[tuple[int, dict]]:
    checks = [item["dossier"] for item in page.entries]
    checks.extend(guard for item in page.entries for guard in item.get("guards", ()))
    flag_memory(profile, checks)
    blocked = {d["id"] for d in checks if blocked_by_memory(d["memory"], new_only=page.new_only)}
    eligible = []
    parents = {item["dossier"]["compare_with"]["id"] for item in page.entries if "stamp" in item}
    visible = _parents(profile, page, parents)
    for index, item in enumerate(page.entries):
        dossier = item["dossier"]
        if valid_through_expired(item["row"].get("feed_valid_through") or ""):
            continue
        if dossier["id"] in blocked or any(d["id"] in blocked for d in item.get("guards", ())):
            continue
        parent = dossier.get("compare_with", {}).get("id")
        if parent and visible.get(parent) != item["stamp"]:
            continue
        eligible.append((index, item))
        if dossier["id"] in parents:
            visible[dossier["id"]] = _stamp(item["row"])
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
        page.aliases = {k for item in items[:count] for guard in item.get("guards", ()) for k in row_keys(guard)}
        cache_postings(slug, evidence[:count])
        watched = [{"id": key, "source": "watch"} for item in items[:count] for key in item["watch"]]
    mark_watch_served(slug, watched, origin="gather")
    return response
