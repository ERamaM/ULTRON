"""ATS boards for the toolkit: list a board's postings that match a profile, and find a company's board fast.

A board whose API returns each posting's text (Ashby, Lever) yields ``open`` dossiers at once, with factual excerpts;
other boards yield ``listed`` dossiers (open on the board, not read yet). A company's board is looked up in the
seed inventory first (no request), then probed on the vendors with a JSON board API only, stopping at the first
board that lists postings; no HTML is scraped.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ultron.core.ats.clients import AtsClientError, fetch_vendor_jobs
from ultron.core.ats.clients.base import AtsPosting, BoardPagination
from ultron.core.discovery.employer_routes import confirms_employer_detail
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.extractors.posting_date import iso_vacancy_date
from ultron.core.extractors.text import same_text
from ultron.core.models import AtsBoardSeed, ExtractedJob
from ultron.core.rules.hard_filters import is_open_status_ok
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import URLRejected
from ultron.seeds import load_inventory
from ultron.seeds.inventory import confirmed_board_claims, inventory_rows, is_unconfirmed_board, make_seed_id
from ultron.seeds.naming import company_key, slug_candidates
from ultron.seeds.ownership import guessed_board_ownership
from ultron.seeds.proposal import Proposal
from ultron.seeds.store import SeedFileError, add_seeds
from ultron.stages.board_listing import MIN_BOARD_TEXT_CHARS
from ultron.stages.candidates import candidate_identity
from ultron.stages.discover import clean_posting, posting_candidate, profile_seed_scope, seed_key
from ultron.stages.filter import in_review_scope
from ultron.stages.watch import profile_matches
from ultron.toolkit.dossier import ProfileContext, listed_dossier, posting_dossier

MAX_LISTED_PER_BOARD = 25
# Vendors whose board API returns each posting's text, so one board request reads all its postings.
TEXT_VENDORS = frozenset({"ashby", "lever", "greenhouse"})
# Vendors whose public board API answers in one JSON request (no HTML fallback), in probing order.
FAST_VENDORS = ("ashby", "greenhouse", "lever", "workable", "recruitee", "teamtailor", "personio")
SLUGS_PER_COMPANY = 3
NETWORK_ERRORS = (AtsClientError, HostBlocked, HttpError, URLRejected, RequestBudgetExceeded, VendorBlocked)
PAYLOAD_ERRORS = (ValueError, KeyError, TypeError, AttributeError)


def cache_row(identity: str, status: str, candidate, job: dict, url: str) -> dict:
    """One inspect cache row: the posting's identity, the URL it was read at, its board and its facts."""
    return {"identity_key": identity, "status": status, "url": url, "source_type": candidate.source_type,
            "source_key": candidate.source_key if candidate.source_type == "ats_api" else "", "job": job,
            **({"unverified_employer": True} if candidate.unverified_employer else {})}


def board_job(seed: AtsBoardSeed, posting: AtsPosting) -> ExtractedJob:
    """The posting a board API returned with its text, as an extracted job."""
    url = normalize_url(posting.apply_url)
    raw = posting.raw_payload or {}
    # Greenhouse falls back to updated_at when it has no publication date: an edit date is never a publication date.
    published = raw.get("first_published") if seed.ats == "greenhouse" else posting.posted_at
    return ExtractedJob(apply_url=url, domain=domain_of(url), title=posting.title, company=seed.company,
                        location=posting.location, remote_text=posting.remote_hint, body_text=posting.description,
                        apply_available=True, posting_date=str(published) if published else None,
                        posting_date_verified=seed.ats == "greenhouse" and iso_vacancy_date(published) is not None)


def board_status(job: ExtractedJob) -> str:
    """``open``, or ``closed`` when the posting text says it is filled or expired (the rule ``fetch`` applies)."""
    open_ok = is_open_status_ok(job.body_text, job.apply_available, job.is_open_hint, expired=job.valid_through_expired)
    return "open" if open_ok else "closed"


def list_board(seed: AtsBoardSeed, client, timeout: int, *,
               pagination: BoardPagination | None = None,
               keep: Callable[[AtsPosting], bool] | None = None) -> list[AtsPosting]:
    """Read a board, optionally retaining complete pages at a discovery deadline or reserve.

    ``keep`` leaves out postings before their text is cleaned, which a large board needs.
    """
    jobs = fetch_vendor_jobs(seed.ats, seed.board_identifier, client=client, timeout=timeout,
                             include_content=True, pagination=pagination)
    return [clean_posting(p) for p in jobs if keep is None or keep(p)]


def _confirms_listed_title(job: ExtractedJob, title: str) -> bool:
    evidence = job._field_provenance
    if evidence.get("posting_detail") == "workday_cxs":
        return same_text(job.title, title)
    if evidence.get("title") in {None, "ats_hint", "unknown"}:
        return False
    if confirms_employer_detail(job, title):
        return True
    # Vendor selectors can supersede an identical structured title on a page with a single-word button.
    return (evidence["title"] == "selector" and evidence.get("company") in {"jsonld", "microdata"}
            and job.apply_available and same_text(job.title, title))


def board_detail_rejection(job: ExtractedJob, title: str, requested: str, final: str, profile: dict) -> str:
    """Return the rejection reason for a partial board's detail page, or empty string when confirmed."""
    expected = normalize_url(requested)
    if not (all(normalize_url(url) == expected for url in (final, job.apply_url) if url)
            and len(job.body_text.strip()) >= MIN_BOARD_TEXT_CHARS and _confirms_listed_title(job, title)):
        return "unconfirmed_board_detail"
    if not in_review_scope(job, profile.get("criteria")):
        return "out_of_review_scope"
    return ""


def confirms_board_detail(job: ExtractedJob, title: str, requested: str, final: str, profile: dict) -> bool:
    """Verify a partial board's hint against the actual posting at the same destination."""
    return not board_detail_rejection(job, title, requested, final, profile)


def board_dossiers(seed: AtsBoardSeed, postings: list[AtsPosting], context: ProfileContext, *,
                   detail: bool = False, skip: set[str] = frozenset(),
                   keep_all: bool = False, limit: int | None = MAX_LISTED_PER_BOARD,
                   unverified_employer: bool | None = None) -> tuple[list[dict], list[dict]]:
    """``(dossiers, cache rows)`` of a board's postings that match the profile, leaving out ``skip`` identities.

    With ``keep_all`` every posting of the board comes back (so a requested posting is found even when its title
    does not match the profile); those that do not match carry ``matches: False``. ``unverified_employer`` is the
    board's ownership verdict (``is_unconfirmed_board``); when ``None`` it is read from ``seed``'s own row.
    """
    dossiers, cache = [], []
    matching = profile_matches(postings, context.profile)
    chosen = postings if keep_all else matching[:limit]
    matched = {id(posting) for posting in matching}
    for posting in chosen:
        candidate = posting_candidate(seed, posting, unverified_employer=unverified_employer)
        if candidate is None:
            continue
        identity = candidate_identity(candidate.model_dump())
        if identity in skip:
            continue
        if posting.description:
            job = board_job(seed, posting)
            status = board_status(job)
            dossier = posting_dossier(job, identity, status, detail=detail, profile=context.profile)
            dossier["board"] = seed_key(seed)
            reading = cache_row(identity, status, candidate, job.model_dump(mode="json"), candidate.normalized_url)
        else:
            dossier = listed_dossier(posting, identity, seed.company, seed_key(seed))
            job = {"apply_url": candidate.normalized_url, "title": posting.title, "company": seed.company,
                   "location": posting.location}
            reading = cache_row(identity, "listed", candidate, job, candidate.normalized_url)
        if candidate.provider_job_key:
            reading["provider_job_key"] = candidate.provider_job_key
        cache.append(reading)
        if candidate.unverified_employer:
            dossier["unverified_employer"] = True
        if keep_all and id(posting) not in matched:
            dossier["matches"] = False
        dossiers.append(dossier)
    return dossiers, cache


def remember_board(seed: AtsBoardSeed, context: ProfileContext) -> None:
    """Add a board proven to be the company's to the profile's seed inventory (best effort), stored with the
    profile's region (``profile_seed_scope``) like boards verified during a run."""
    slug = context.profile_slug
    try:
        add_seeds([seed.model_copy(update={"profiles": [slug], "source_type": "toolkit_company_lookup"})],
                  profile_slug=slug, country_scope=profile_seed_scope(context.profile))
    except (OSError, ValueError, SeedFileError):
        return


def inventory_board(name: str) -> AtsBoardSeed | None:
    """The stored seed of a company with this name (no request), else ``None``."""
    wanted = company_key(name)
    if not wanted:
        return None
    return next((seed for seed in load_inventory(None) if company_key(seed.company) == wanted), None)


def probe_board(name: str, client, timeout: int) -> tuple[AtsBoardSeed | None, list[AtsPosting]]:
    """Return a fast-vendor board of ``name`` whose ownership is unconfirmed.

    A board the vendor reports under another company is skipped. One the vendor reports under ``name`` is
    returned at once; one reporting no name is kept only
    when no other board answers, also unconfirmed.
    """
    proposal = Proposal(company=name)
    fallback: tuple[AtsBoardSeed, list[AtsPosting]] | None = None
    for slug in slug_candidates(name, "")[:SLUGS_PER_COMPANY]:
        for vendor in FAST_VENDORS:
            seed = AtsBoardSeed(seed_id=make_seed_id(vendor, slug), company=name, ats=vendor, board_identifier=slug)
            try:
                postings = list_board(seed, client, timeout)
            except NETWORK_ERRORS + PAYLOAD_ERRORS:
                continue
            if not postings:
                continue
            ownership = guessed_board_ownership(proposal, postings)
            if ownership == "name_match":  # the tenant's own claim: the best guess, still unconfirmed
                return seed, postings
            if ownership == "ownership_unknown" and fallback is None:
                fallback = (seed, postings)
    return fallback if fallback is not None else (None, [])


def company_dossiers(name: str, client, timeout: int, context: ProfileContext, *,
                     detail: bool = False) -> tuple[list[dict], list[dict], dict[str, Any] | None]:
    """``(dossiers, cache rows, miss)``: a company's matching postings, or a miss record when it has none."""
    seed = inventory_board(name)
    confirmed = seed is not None and not is_unconfirmed_board(seed, confirmed_board_claims(inventory_rows(None)))
    postings: list[AtsPosting] = []
    if seed is not None:
        try:
            postings = list_board(seed, client, timeout)
        except NETWORK_ERRORS + PAYLOAD_ERRORS:
            seed = None
    if seed is None:
        seed, postings = probe_board(name, client, timeout)
        confirmed = False
    if seed is None:
        return [], [], {"company": name, "status": "no_board"}
    if confirmed and context.profile_slug:
        remember_board(seed, context)
    dossiers, cache = board_dossiers(seed, postings, context, detail=detail, unverified_employer=not confirmed)
    if not dossiers:
        return [], [], {"company": name, "status": "no_match", "board": seed_key(seed), "listed": len(postings)}
    if not confirmed:
        for dossier in dossiers:
            dossier["board_confirmed"] = False
    return dossiers, cache, None
