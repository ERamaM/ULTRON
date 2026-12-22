"""Quick dossiers backed by complete listings in approved feeds, separate from ordinary web hits."""

from __future__ import annotations

import time
from dataclasses import dataclass

from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.extractors.jsonld import valid_through_expired
from ultron.core.extractors.posting_date import iso_vacancy_date
from ultron.core.feeds.attribution import credited_source
from ultron.core.feeds.himalayas import same_job_links
from ultron.core.feeds.open_index import SOURCE_ID as OPEN_INDEX
from ultron.core.feeds.teaching_vacancies import SOURCE_ID as TEACHING_VACANCIES
from ultron.core.feeds.teaching_vacancies import is_teaching_vacancy_url
from ultron.core.feeds.urls import redirect_targets
from ultron.core.rules.term_matching import normalize_text
from ultron.stages.board_listing import MAX_BOARD_TEXT_CHARS
from ultron.stages.candidates import candidate_identity
from ultron.stages.feed_listing import FEED_SOURCE_PREFIX, employer_copies, feed_listing_job
from ultron.stages.feed_sources import ROLE_SOURCE_PREFIX
from ultron.stages.feeds import listing_candidate
from ultron.stages.filter import in_review_scope
from ultron.stages.watch import as_postings, profile_matches
from ultron.toolkit.boards import board_status, cache_row
from ultron.toolkit.dossier import posting_dossier


@dataclass(slots=True)
class FeedPosting:
    """A posting read at its source, carrying both the public facts and the local reading."""

    dossier: dict
    cache: dict
    in_scope: bool
    conflicting_version: bool = False

    def refresh_expiry(self) -> None:
        """A listing may expire while other pages or providers finish discovery."""
        if self.dossier["status"] == "open" and valid_through_expired(self.cache.get("feed_valid_through") or ""):
            self.cache["job"]["valid_through_expired"] = True
            self.dossier["status"] = self.cache["status"] = "closed"

    @property
    def reviewable(self) -> bool:
        """Whether the complete posting is open and fits the location constraints."""
        return self.dossier["status"] == "open" and self.in_scope and not self.conflicting_version


def _matches_source(row: dict, source_id: str) -> bool:
    url = row.get("url")
    if not isinstance(url, str) or is_blocked_source(url) or redirect_targets(url):
        return False
    if source_id == ROLE_SOURCE_PREFIX + "himalayas":
        return same_job_links(url, row.get("listing_url"))
    # The index's selection already keeps only employers' own postings.
    return source_id == OPEN_INDEX or (source_id == TEACHING_VACANCIES and is_teaching_vacancy_url(url))


def read_listing(row: dict, source_id: str, profile: dict, *, detail: bool) -> FeedPosting | None:
    """Read an eligible API row using the same evidence and expiry checks as a Full sweep."""
    # Older role-search cache entries silently discarded expiry dates.
    if "valid_through" not in row or not _matches_source(row, source_id):
        return None
    if row.get("description_truncated") or len(str(row.get("description") or "")) > MAX_BOARD_TEXT_CHARS:
        return None
    candidate = listing_candidate(source_id, row)
    if candidate is None or not candidate.ats_company or not candidate.ats_title:
        return None
    job = feed_listing_job(candidate)
    if job is None:
        return None
    identity = candidate_identity(candidate.model_dump())
    job.posting_date = iso_vacancy_date(job.posting_date)
    job.posting_date_verified = bool(job.posting_date)
    status = board_status(job)
    # Keep the application link exactly as supplied, including the source's tracking query.
    job.apply_url = candidate.application_url or job.apply_url
    dossier = posting_dossier(job, identity, status, detail=detail, profile=profile)
    source = OPEN_INDEX if source_id == OPEN_INDEX else credited_source(candidate.listing_url)
    dossier.update(source=source, listing_url=candidate.listing_url)
    cached = cache_row(identity, status, candidate, job.model_dump(mode="json"), job.apply_url)
    cached.update(listing_url=candidate.listing_url, feed_valid_through=candidate.feed_valid_through,
                  feed_display={key: dossier[key] for key in ("title", "company")})
    return FeedPosting(dossier, cached, in_review_scope(job, profile.get("criteria")))


def matching_feed_rows(rows: list[dict], profile: dict) -> list[dict]:
    """Retain the original feed data for postings that pass the ordinary title and location filters."""
    postings = as_postings(rows)
    selected = {id(p) for p in profile_matches(postings, profile)}
    return [row for row, posting in zip(rows, postings, strict=True) if id(posting) in selected]


_EVIDENCE_FIELDS = ("url", "listing_url", "title", "company_name", "location", "remote_hint", "posted",
                    "description", "valid_through", "full_description", "description_truncated")


class ListingPages:
    """Validate a complete API page before waiting on its next page or role query."""

    def __init__(self, source_id: str, profile: dict, *, detail: bool, deadline: float | None) -> None:
        self.source_id, self.profile = source_id, profile
        self.detail, self.deadline = detail, deadline
        self.matched: list[dict] = []
        self._seen: set[tuple] = set()
        self._items: list[FeedPosting] = []
        self._unverified: list[dict] = []
        self._timed_out = False

    def accept(self, rows: list[dict]) -> None:
        """Read each distinct version once. Even a filtered revision can invalidate an earlier opening."""
        matched = matching_feed_rows(rows, self.profile)
        self.matched.extend(matched)
        selected = {id(row) for row in matched}
        self._unverified.extend(row for row in rows if id(row) not in selected)
        for row in matched:
            key = tuple(row.get(field) for field in _EVIDENCE_FIELDS)
            if key in self._seen:
                continue
            self._seen.add(key)
            if self.deadline is not None and time.monotonic() >= self.deadline:
                self._timed_out = True
                self._unverified.append(row)
            elif item := read_listing(row, self.source_id, self.profile, detail=self.detail):
                self._items.append(item)
            else:
                self._unverified.append(row)

    def complete(self, status: dict) -> list[FeedPosting]:
        """Withhold conflicting evidence, even across terms, pages or alternate URL spellings."""
        if self._timed_out:
            status.update(status="partial", listing_timeout=True)
        if self._items and self._unverified:
            uncertain = {candidate_identity({"source_url": row["url"]}) for row in self._unverified
                         if _matches_source(row, self.source_id)}
            for item in self._items:
                # Keep the identity in the catalog so a role search cannot reintroduce it as a bare link.
                item.conflicting_version = item.dossier["id"] in uncertain
        return self._items


def listing_evidence(cache: dict[str, dict], recent: dict[str, dict]) -> dict[str, dict]:
    """Bind the submitted ID to an actual delivered API posting. An empty record means it expired."""
    evidence = {}
    for identity, record in cache.items():
        source = str(record.get("source_type") or "")
        if not source.startswith(FEED_SOURCE_PREFIX):
            continue
        evidence[identity] = {}
        url = record.get("url")
        if (recent.get(url) is record and identity == candidate_identity({"source_url": url})
                and _matches_source(record, source.removeprefix(FEED_SOURCE_PREFIX))):
            evidence[identity] = record
    return evidence


def _role(row: dict) -> tuple[str, ...]:
    return tuple(normalize_text(str(row.get(k) or "")) for k in ("company", "title", "location"))


def _known_routes(postings: list[FeedPosting], resolved: dict[str, str]) -> dict[str, str]:
    """Reuse an earlier employer destination across tracking variants only when unambiguous."""
    routes = resolved.copy()
    targets: dict[str, set[str]] = {}
    for url, target in resolved.items():
        if target:
            targets.setdefault(normalize_url(url), set()).add(target)
    for posting in postings:
        link = posting.dossier["url"]
        destinations = targets.get(normalize_url(link))
        if destinations and len(destinations) == 1:
            routes[link] = next(iter(destinations))
    return routes


class Catalog:
    """Read complete listings once, retaining direct employers and all ordinary review positions."""

    def __init__(self, postings: list[FeedPosting], resolved: dict[str, str]) -> None:
        """Prefer the known route to the employer. Across repeated listings, a closure wins."""
        self.by_identity: dict[str, FeedPosting] = {}
        self.routes = _known_routes(postings, resolved) if postings else resolved
        for item in postings:
            item.refresh_expiry()
            link = item.dossier["url"]
            key = item.dossier["id"]
            if not self.routes.get(link) and (key not in self.by_identity or not item.reviewable):
                self.by_identity[key] = item

    def reuse(self, rows: list[dict], opened: list[dict], caches: list[dict]) -> list[dict]:
        """Retain a normal web or watch candidate's priority when its feed already supplied the facts."""
        if not self.by_identity:
            return rows
        remaining = []
        for row in rows:
            item = self.by_identity.get(row["id"])
            if item is None:
                remaining.append(row)
            elif item.reviewable and row["kind"] != "aggregator":
                opened.append(item.dossier)
                caches.append(item.cache)
        return remaining

    def eligible(self, readings: list[dict], ordinary: list[dict], *,
                 comparison_only: bool = False) -> list[FeedPosting]:
        """Keep same-role siblings of a web-promoted catalog entry separate from ordinary additions."""
        if not self.by_identity:
            return []
        ids = {row["id"] for row in ordinary}
        roles = {_role(row) for row in ordinary if row.get("company")
                 and (not comparison_only or row["id"] in self.by_identity)}
        if comparison_only and not roles:
            return []
        available = [
            item for item in self.by_identity.values()
            if item.reviewable and item.dossier["id"] not in ids
            and (_role(item.dossier) in roles) == comparison_only
        ]
        rows = [item.cache for item in available]
        visible = {r["id"] for r in ordinary if r.get("status") == "open"}
        rows.extend(r for r in readings if r.get("source_type") == "ats_api"
                    and r.get("identity_key") in visible and not r.get("unverified_employer"))
        copies = employer_copies([{**r, "candidate": r} for r in rows])
        return [item for pos, item in enumerate(available) if pos not in copies]
