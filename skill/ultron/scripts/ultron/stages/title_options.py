"""Bounded title suggestions from a Full sweep and explicit requests for a second role check.

A suggestion only points back to an observed opening. Selecting it supplies a web link, never
an ATS fingerprint, authorization for a host, or evidence that an applicant is eligible.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.discovery.employer_routes import confirms_employer_detail
from ultron.core.discovery.prefilter import is_clearly_ineligible_at_discovery
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import AtsBoardSeed, CandidateUrl, ExtractedJob
from ultron.core.ranker.final_rows import STALE_POSTING_DAYS
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.geography import geo_scope, location_scope
from ultron.core.rules.role_matching import names_excluded_title
from ultron.core.rules.term_matching import find_terms
from ultron.core.text_clean import clean_text
from ultron.seeds.ownership import observed_company_keys
from ultron.stages.board_listing import matches_listing_source
from ultron.stages.candidates import candidate_identity, hit_drop_reason, is_listing, web_candidate
from ultron.stages.expansion import first_party_site
from ultron.stages.filter import names_excluded_level

MAX_OPTIONS = 300
MAX_ROLE_REVIEWS = 12
_MAX_TITLE = 160


def _board(url: str) -> str:
    seed = extract_seed_from_url(url, "")
    return ":".join(seed_identity(seed.ats, seed.board_identifier)) if seed else ""


def _usable(url: str, board: str) -> bool:
    if len(url) > 4096 or not url.startswith("https://"):
        return False
    try:
        if urlsplit(url).port not in {None, 443} or hit_drop_reason(url):
            return False
        normalized = normalize_url(url)
        return (
            is_direct_supported_ats_host(domain_of(url))
            and _board(url) == _board(normalized) == board
            and not is_listing(web_candidate({}, normalized, set(), 0), False)
        )
    except ValueError:
        return False


def _posting_link(posting: AtsPosting, board: str) -> str:
    url = str(posting.apply_url or "").strip()
    if not board.startswith("greenhouse:"):
        return url
    # Read the listed host directly. Greenhouse's canonical API link can redirect to the other host.
    listed = str((posting.raw_payload or {}).get("absolute_url") or "").strip()
    if not listed:
        return url
    if not _usable(listed, board) or not _usable(url, board):
        return ""
    return listed if canonical_job_identity(listed).identity_key == canonical_job_identity(url).identity_key else ""


def short_label(text: str) -> bool:
    """Whether a short label is printable and contains no markup, email or apparent URL."""
    return len(text) <= _MAX_TITLE and text.isprintable() and not any(
        marker in text for marker in ("@", "://", "<", ">", "www.")
    )


@dataclass
class _Opening:
    url: str
    company: str
    title: str
    location: str


class BoardOptions:
    """Collect role misses on confirmed boards with demand, in rotation across those boards."""

    def __init__(self, profile: dict, titles: RoleFamilyTitles, demand: frozenset[str], leads: list[dict]):
        self.criteria = profile.get("criteria") or {}
        self.titles = titles
        self.geo = geo_scope(profile)
        self.remote = is_remote_required(self.criteria)
        self.excluded = location_scope(profile)["excluded_terms"]
        self.demand = demand
        self.names = {
            key for row in leads if titles.matches(row.get("title") or "") or titles.matches(row.get("demand_title") or "")
            for key in observed_company_keys(row.get("company") or "")
        }
        self.queues: deque[Iterator[_Opening]] = deque()
        self._known: set[str] = set()

    def collect(self, seed: AtsBoardSeed, candidates: list[CandidateUrl], misses: list[AtsPosting]) -> None:
        """Register a confirmed board, including one where all the job titles are unconventional."""
        if not misses or len(self.queues) >= MAX_OPTIONS or not clean_text(seed.company):
            return
        board = ":".join(seed_identity(seed.ats, seed.board_identifier))
        if board not in self.demand and not self.names.intersection(observed_company_keys(seed.company)):
            return
        sibling = next((item.source_url for item in candidates
                        if not item.unverified_employer and _usable(item.source_url, board)), "")
        if candidates and not sibling:
            return
        self.queues.append(self._openings(board, seed, sibling, misses))

    def _eligible(self, posting: AtsPosting) -> bool:
        title = posting.title
        if not title or not short_label(title) or find_terms(title, self.titles.title_vocabulary.excluded_terms):
            return False
        if names_excluded_title(title, self.criteria) or names_excluded_level(title, self.criteria, self.titles.role_terms):
            return False
        return not is_clearly_ineligible_at_discovery(
            posting, geo=self.geo, remote_required=self.remote, excluded_location_terms=self.excluded,
        )

    def _openings(
        self, board: str, seed: AtsBoardSeed, sibling: str, misses: list[AtsPosting],
    ) -> Iterator[_Opening]:
        seen: set[tuple[str, str]] = set()
        for posting in misses:
            location = clean_text(" | ".join(x for x in (posting.location, posting.remote_hint) if x))
            key = posting.title.casefold(), location.casefold()
            if key in seen or not short_label(location) or not self._eligible(posting):
                continue
            url = _posting_link(posting, board)
            if not _usable(url, board) or not matches_listing_source(seed, posting, sibling):
                continue
            identity = canonical_job_identity(url).identity_key
            if identity not in self._known:
                self._known.add(identity)
                seen.add(key)
                yield _Opening(url, clean_text(seed.company), posting.title, location)

    def remaining(self, run_id: str, prior: list[CandidateUrl | dict]) -> list[dict]:
        """Exclude all ordinary candidates before limiting the menu, irrespective of board order."""
        self._known.update(candidate_identity(row if isinstance(row, dict) else row.model_dump()) for row in prior)
        selected = []
        while self.queues and len(selected) < MAX_OPTIONS:
            queue = self.queues.popleft()
            if item := next(queue, None):
                selected.append(_choice(run_id, item))
                self.queues.append(queue)
        return selected


def _choice(run_id: str, item: _Opening) -> dict:
    fields = vars(item)
    encoded = json.dumps([run_id, fields], sort_keys=True).encode()
    return {**fields, "title_choice": hashlib.sha256(encoded).hexdigest()[:16]}


def visible(budget: dict) -> list[dict]:
    """Only share choice keys, titles and location hints, never private URL parameters."""
    return [{key: row[key] for key in ("title_choice", "title", "location")} for row in budget.get("options", ())]


def resolve(rows: list, budget: dict) -> list:
    """Translate opaque choices and validate explicit review requests before claiming an extension."""
    options = {row["title_choice"]: row for row in budget.get("options", ())}
    resolved = []
    count = 0
    for row in rows:
        if isinstance(row, dict):
            if "title_choice" in row:
                key = row["title_choice"]
                if len(row) != 1 or not isinstance(key, str) or key not in options:
                    raise ValueError("Expected one current title_choice with no other fields")
                row = {**options[key], "review_role": True}
            if type(row.get("review_role", False)) is not bool:
                raise ValueError("review_role must be a boolean")
            if row.get("review_role"):
                if not isinstance(title := row.get("title"), str) or not title.strip() or not short_label(title):
                    raise ValueError("A role review needs the exact posting title (up to 160 characters)")
                count += 1
        resolved.append(row)
    if count > MAX_ROLE_REVIEWS:
        raise ValueError(f"At most {MAX_ROLE_REVIEWS} role reviews in one extension")
    return resolved


def confirms_employer(item: CandidateUrl, job: ExtractedJob) -> bool:
    """Check independent job and organization evidence on the named employer’s own site."""
    sources = job._field_provenance
    return (
        sources.get("company") in {"jsonld", "microdata", "selector", "meta_og"}
        and sources.get("title") not in {None, "ats_hint", "unknown"}
        and bool(first_party_site(item.normalized_url, job.company))
        and confirms_employer_detail(job, item.hit_title)
    )


def local_title_evidence(item: CandidateUrl, job: ExtractedJob, titles: tuple[str, ...]) -> str:
    """Identify a corroborated, active local title while the page's field provenance is still available."""
    if not titles or not item.hit_title or not find_terms(job.title, titles):
        return ""
    if (item.source_type != "web_search" or item.query_bucket == "extension" or item.unverified_employer
            or not item.normalized_url.startswith("https://") or not short_label(job.title)):
        return ""
    employer = confirms_employer(item, job)
    if not confirms_role_title(item, job, employer=employer):
        return ""
    return "employer" if employer else "ats"


def _active_evidence(job: ExtractedJob) -> bool:
    # A primary keyword match does not require this extra evidence. For an alternative title,
    # accept an application signal in the text or a recent verified date on the posting itself.
    if job.apply_available:
        return True
    if not job.posting_date_verified or not job.posting_date:
        return False
    try:
        posted = date.fromisoformat(job.posting_date[:10])
    except ValueError:
        return False
    return 0 <= (datetime.now(UTC).date() - posted).days <= STALE_POSTING_DAYS


def confirms_role_title(item: CandidateUrl, job: ExtractedJob, *, employer: bool) -> bool:
    """Require the exact observed title and independent employer or vendor posting evidence."""
    if collapse_whitespace(job.title).casefold() != collapse_whitespace(item.hit_title).casefold():
        return False
    if item.company_hint and not observed_company_keys(item.company_hint).intersection(observed_company_keys(job.company)):
        return False
    if not _active_evidence(job) or normalize_url(job.apply_url) != item.normalized_url:
        return False
    if employer:
        return True
    if job._field_provenance.get("title") in {None, "ats_hint", "unknown"}:
        return False
    return (job._field_provenance.get("company") in {"jsonld", "microdata", "selector"}
            and is_direct_supported_ats_host(item.domain) and bool(_board(item.normalized_url))
            and confirms_employer_detail(job, item.hit_title))
