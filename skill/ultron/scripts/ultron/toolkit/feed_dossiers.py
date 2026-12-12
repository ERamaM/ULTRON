"""Quick dossiers backed by complete listings in approved feeds, separate from ordinary web hits."""

from __future__ import annotations

from dataclasses import dataclass

from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.feeds.attribution import credited_source
from ultron.core.feeds.himalayas import same_job_links
from ultron.core.feeds.teaching_vacancies import SOURCE_ID as TEACHING_VACANCIES
from ultron.core.feeds.teaching_vacancies import is_teaching_vacancy_url
from ultron.core.feeds.urls import redirect_targets
from ultron.core.rules.term_matching import normalize_text
from ultron.stages.candidates import candidate_identity
from ultron.stages.feed_listing import FEED_SOURCE_PREFIX, employer_copies, feed_listing_job
from ultron.stages.feed_sources import ROLE_SOURCE_PREFIX
from ultron.stages.feeds import listing_candidate
from ultron.toolkit.boards import board_status, cache_row
from ultron.toolkit.dossier import posting_dossier


@dataclass(slots=True)
class FeedPosting:
    """A posting read at its source, carrying both the public facts and the local reading."""

    dossier: dict
    cache: dict


def _matches_source(row: dict, source_id: str) -> bool:
    url = row.get("url")
    if not isinstance(url, str) or is_blocked_source(url) or redirect_targets(url):
        return False
    if source_id == ROLE_SOURCE_PREFIX + "himalayas":
        return same_job_links(url, row.get("listing_url"))
    return source_id == TEACHING_VACANCIES and is_teaching_vacancy_url(url)


def read_listing(row: dict, source_id: str, profile: dict, *, detail: bool) -> FeedPosting | None:
    """Read an eligible API row using the same evidence and expiry checks as a Full sweep."""
    if not _matches_source(row, source_id):
        return None
    candidate = listing_candidate(source_id, row)
    if candidate is None or not candidate.ats_company or not candidate.ats_title:
        return None
    job = feed_listing_job(candidate)
    if job is None:
        return None
    identity = candidate_identity(candidate.model_dump())
    status = board_status(job)
    # Keep the application link exactly as supplied, including the source's tracking query.
    job.apply_url = candidate.application_url or job.apply_url
    dossier = posting_dossier(job, identity, status, detail=detail, profile=profile)
    dossier.update(source=credited_source(candidate.listing_url), listing_url=candidate.listing_url)
    cached = cache_row(identity, status, candidate, job.model_dump(mode="json"), job.apply_url)
    cached.update(listing_url=candidate.listing_url, feed_valid_through=candidate.feed_valid_through)
    return FeedPosting(dossier, cached)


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


class Catalog:
    """Read complete listings once, retaining direct employers and all ordinary review positions."""

    def __init__(self, postings: list[FeedPosting], resolved: dict[str, str]) -> None:
        """Prefer the known route to the employer. Across repeated listings, a closure wins."""
        self.by_url: dict[str, FeedPosting] = {}
        if not postings:
            return
        known = {normalize_url(url) for url, target in resolved.items() if target}
        for item in postings:
            url = normalize_url(item.dossier["url"])
            if url not in known and (url not in self.by_url or item.dossier["status"] == "closed"):
                self.by_url[url] = item

    def covers(self, row: dict) -> bool:
        """Whether the source supplied this very posting and it needs no detail request."""
        return bool(self.by_url) and normalize_url(row["url"]) in self.by_url

    def eligible(self, readings: list[dict], ordinary: list[dict]) -> list[FeedPosting]:
        """Exclude closed postings, repeat identities and copies of an employer's own listing."""
        if not self.by_url:
            return []
        ids = {row["id"] for row in ordinary}
        roles = {_role(row) for row in ordinary if row.get("company")}
        available = [
            item for item in self.by_url.values()
            if item.dossier["status"] == "open" and item.dossier["id"] not in ids and _role(item.dossier) not in roles
        ]
        rows = [item.cache for item in available]
        rows.extend(r for r in readings if r.get("source_type") == "ats_api" and not r.get("unverified_employer"))
        copies = employer_copies([{**r, "candidate": r} for r in rows])
        return [item for pos, item in enumerate(available) if pos not in copies]
