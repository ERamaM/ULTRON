"""Reusing public board descriptions in fetch.

Lever identifies its application form on the board. Ashby pages also carry applicant restrictions, so an Ashby
listing is only a fallback. Only unambiguous listings for the requested board and public posting are eligible.

The Greenhouse board API used by ``discover`` returns each posting's text, publication and update dates. A Greenhouse
board posting carries them on its candidate row, and ``fetch`` builds the job from them instead of re-reading the
posting page and the per-job API. The listing itself is the evidence that the posting is open.

This holds for a board whose postings live on the company's own site (``?gh_jid=`` URLs) too: its candidate links the
Greenhouse job URL, which only redirects there. Reading those pages cost two or three Greenhouse requests per posting
(the job URL, its ``job-boards`` redirect and often the per-job API behind a script-rendered page): in a balanced run
they spent most of Greenhouse's fetch share and 48 postings of such boards went unfetched. The company page's JSON-LD
(a ``validThrough`` deadline, ``applicantLocationRequirements``) is given up for them; the listing's location stays.
A posting whose listing had no text (a board too large to list with it) is read from the per-job API in one request.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from ultron.core.ats.board_policy import board_is_valid
from ultron.core.ats.clients.base import AtsPosting
from ultron.core.ats.registry import GENERIC_BOARD_IDENTIFIERS
from ultron.core.ats.vendors import domain_matches
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.extractors.jsonld import matches_empty_board_posting
from ultron.core.extractors.posting_date import iso_vacancy_date
from ultron.core.extractors.text import SHELL_TEXT_LIMIT, html_to_text, is_challenge_text, same_text, script_placeholder
from ultron.core.feeds.urls import is_aggregator_board
from ultron.core.models import AtsBoardSeed, CandidateUrl, ExtractedJob, JobRawPage
from ultron.core.rules.hard_filters_data import (
    DISALLOWED_REMOTE_TERMS,
    ONSITE_TERMS,
    REMOTE_HINT_TERMS,
    STRONG_REMOTE_POSITIVE_TERMS,
    WORK_FROM_HOME_TERMS,
)
from ultron.core.rules.term_matching import normalize_text
from ultron.core.text_clean import clean_lines, clean_text

# The posting text limit the page extractor and the geography and language rules apply.
MAX_BOARD_TEXT_CHARS = 30_000
# Shorter listing text is not a usable posting body: such a row is fetched like any other.
MIN_BOARD_TEXT_CHARS = 80
# Candidate fields that carry board or feed listing data to ``fetch``.
BOARD_LISTING_FIELDS = frozenset({"board_text", "board_posting_url", "board_published_at", "board_updated_at"})


def _greenhouse_hosted(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    return parsed.scheme == "https" and domain_matches(host, "greenhouse.io")


def _listing_posting_url(posting: AtsPosting) -> str:
    """The posting's Greenhouse URL: its listed ``absolute_url`` when Greenhouse hosts it, else the job URL the client
    built from its id (a company-site ``absolute_url`` is never followed); ``""`` when neither is on Greenhouse."""
    listed = str((posting.raw_payload or {}).get("absolute_url") or "").strip()
    for url in (listed, str(posting.apply_url or "").strip()):
        if _greenhouse_hosted(url):
            return url
    return ""


_HOSTS = {"ashby": ("jobs.ashbyhq.com",), "lever": ("jobs.lever.co", "jobs.eu.lever.co")}
_JOB_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _same_board(vendor: str, left: str, right: str) -> bool:
    # Ashby URLs keep the board's display case. Lever routes by the exact token.
    return left == right or (vendor == "ashby" and left.isascii() and left.lower() == right.lower())


def _hosted_listing(vendor: str, board: str, url: str) -> bool:
    """Check the entire public URL, including its tenant, without folding Lever's region or path."""
    prefix, _, job_id = url.rpartition("/")
    if not _JOB_ID.fullmatch(job_id) or board.lower() in GENERIC_BOARD_IDENTIFIERS or not board_is_valid(vendor, board):
        return False
    return (any(_same_board(vendor, prefix, f"https://{host}/{board}") for host in _HOSTS[vendor])
            and not is_blocked_source(url) and not is_aggregator_board(url))


def matches_listing_source(seed: AtsBoardSeed, posting: AtsPosting, sibling_url: str) -> bool:
    """Bind Ashby and Lever alternatives to the confirmed seed and the board that supplied them."""
    vendor, board = seed.ats, seed.board_identifier
    if vendor not in _HOSTS:
        return True
    if sibling_url and not _hosted_listing(vendor, board, sibling_url):
        return False
    source = sibling_url.rpartition("/")[0] or posting.listing_board
    return (_hosted_listing(vendor, board, posting.apply_url)
            and _same_board(vendor, source, posting.apply_url.rpartition("/")[0])
            and (not posting.listing_board or _same_board(vendor, source, posting.listing_board)))


def _complete_body(text: str) -> bool:
    return (MIN_BOARD_TEXT_CHARS <= len(text) <= MAX_BOARD_TEXT_CHARS
            and not is_challenge_text(text) and not script_placeholder(text))


def _unambiguous_status(raw: dict) -> bool:
    # These listings have no documented deadline/status fields. Leave any such evidence to the page extractor.
    return (all(raw.get(field, False) is False for field in ("isClosed", "isArchived", "isDraft", "isExpired"))
            and all(raw.get(field, True) is True for field in ("isOpen", "isListed", "isVisible"))
            and not any(raw.get(field) for field in (
                "state", "status", "closedAt", "archivedAt", "expiresAt", "validThrough", "applicationDeadline",
                "applicantLocationRequirements",
            )))


def _named(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _onsite_label(workplace: str) -> bool:
    return bool(re.fullmatch(r"on[-_ ]?site", workplace.lower()))


def _ashby_evidence(raw: dict, url: str) -> bool:
    places = raw.get("secondaryLocations", [])
    # Match the page's UUID to its id or its application URL. If both are present both have to match.
    if "applyUrl" not in raw and "id" not in raw:
        return False
    if _onsite_label(raw.get("workplaceType", "")) and raw.get("isRemote") is not False:
        return False
    return (raw.get("isListed") is True and raw.get("jobUrl") == url and _named(raw.get("location"))
            and ("applyUrl" not in raw or raw["applyUrl"] == f"{url}/application")
            and isinstance(raw.get("isRemote", False), bool)
            and isinstance(places, list) and all(isinstance(p, dict) and _named(p.get("location")) for p in places)
            and (not raw.get("isRemote") or _named(raw.get("workplaceType"))))


def _lever_section_matches(raw: dict, name: str) -> bool:
    """Reject missing sections or extra evidence present only in a parallel HTML version."""
    plain = raw.get(f"{name}Plain", "")
    markup = raw.get(name)
    if not markup:
        return plain is None or isinstance(plain, str)
    return (isinstance(plain, str) and isinstance(markup, str) and len(markup) <= 4 * MAX_BOARD_TEXT_CHARS
            and same_text(plain, html_to_text(markup)))


def _lever_evidence(raw: dict, url: str) -> bool:
    categories = raw.get("categories")
    if not isinstance(categories, dict) or not _named(categories.get("location")):
        return False
    places = categories.get("allLocations", [])
    sections = raw.get("lists", [])
    return ("id" in raw and raw.get("hostedUrl") == url and raw.get("applyUrl") == f"{url}/apply"
            and isinstance(places, list) and all(_named(p) for p in places)
            and isinstance(sections, list) and all(_lever_section(s) for s in sections)
            and _named(raw.get("descriptionPlain"))
            and all(_lever_section_matches(raw, name) for name in ("description", "additional", "salaryDescription")))


def _lever_section(section: object) -> bool:
    return (isinstance(section, dict) and _named(section.get("content")) and isinstance(section.get("text", ""), str))


def _listing_matches(vendor: str, posting: AtsPosting, board: str) -> bool:
    url = posting.apply_url
    raw = posting.raw_payload or {}
    if not _hosted_listing(vendor, board, url) or not _unambiguous_status(raw):
        return False
    prefix, _, job_id = url.rpartition("/")
    title = raw.get("title" if vendor == "ashby" else "text")
    if (not _same_board(vendor, posting.listing_board, prefix) or raw.get("id", job_id) != job_id
            or not _named(title) or clean_text(title) != clean_text(posting.title)
            or not isinstance(raw.get("workplaceType", ""), str)):
        return False
    return _ashby_evidence(raw, url) if vendor == "ashby" else _lever_evidence(raw, url)


def _hosted_fields(vendor: str, posting: AtsPosting, board: str) -> dict[str, str]:
    text = (posting.description or "").strip()
    if not _complete_body(text) or not _listing_matches(vendor, posting, board):
        return {}
    raw = posting.raw_payload or {}
    # Only Ashby declares a publication date. Lever createdAt dates the record.
    published = iso_vacancy_date(raw.get("publishedAt")) if vendor == "ashby" else None
    if vendor == "lever" and (salary := clean_lines(raw.get("salaryDescriptionPlain", ""))):
        text = f"{text}\n{salary}"
        if len(text) > MAX_BOARD_TEXT_CHARS:
            return {}
    return {"board_text": text, "board_posting_url": posting.apply_url, "board_published_at": published or ""}


def board_listing_fields(vendor: str, posting: AtsPosting, board: str = "") -> dict[str, str]:
    """Carry complete, tenant-bound board facts to fetch. Other listings still need a page."""
    if vendor in _HOSTS:
        return _hosted_fields(vendor, posting, board)
    raw = posting.raw_payload or {}
    posting_url = _listing_posting_url(posting) if vendor == "greenhouse" else ""
    text = (posting.description or "").strip()
    if not posting_url:
        return {}
    fields = {
        "board_posting_url": posting_url,
        # The listing's posted_at falls back to an edit date: only first_published is a publication date.
        "board_published_at": str(raw.get("first_published") or "").strip(),
        "board_updated_at": str(raw.get("updated_at") or "").strip(),
    }
    # A listing without a usable text (a board too large to list with it) still names the posting's Greenhouse URL:
    # ``fetch`` then reads it from the per-job API (``reads_job_api``).
    return {"board_text": text[:MAX_BOARD_TEXT_CHARS], **fields} if len(text) >= MIN_BOARD_TEXT_CHARS else fields


def reads_job_api(candidate: CandidateUrl) -> bool:
    """Whether ``fetch`` reads a Greenhouse board candidate from the per-job API instead of its page.

    The board listed the posting but gave no usable text: one API call returns what the listing with text would have
    carried, where the posting link costs a redirect and a page.
    """
    return (candidate.source_type == "ats_api" and candidate.source_key.lower().startswith("greenhouse:")
            and len((candidate.board_text or "").strip()) < MIN_BOARD_TEXT_CHARS
            and _greenhouse_hosted(candidate.board_posting_url))


def listed_job(
    candidate: CandidateUrl, *, title: str, company: str, location: str, body_text: str, apply_url: str,
    published: str | None, updated_at: str | None,
) -> ExtractedJob:
    """A listed posting (Greenhouse board, Himalayas feed) as an extracted job; blank fields fall back to the candidate's hints."""
    apply_url = normalize_url(apply_url or candidate.normalized_url)
    published = (published or "").strip() or None
    return ExtractedJob(
        title=clean_text(title or candidate.ats_title),
        company=clean_text(company or candidate.ats_company),
        location=clean_text(location or candidate.ats_location),
        remote_text=clean_text(location or candidate.ats_remote_hint),
        body_text=body_text,
        apply_url=apply_url,
        domain=domain_of(apply_url),
        posting_date=published,
        posting_date_verified=bool(published),
        updated_at=(updated_at or "").strip() or None,
    )


def _hosted_job(candidate: CandidateUrl, vendor: str, board: str) -> ExtractedJob | None:
    url = candidate.board_posting_url
    text = candidate.board_text.strip()
    if (candidate.source_type != "ats_api" or vendor != candidate.matched_vendor
            or candidate.query_id != candidate.source_key
            or url != candidate.source_url or url != candidate.normalized_url
            or not _hosted_listing(vendor, board, url) or candidate.domain != domain_of(url)):
        return None
    if (not _complete_body(text) or not candidate.ats_company.strip() or not candidate.ats_title.strip()
            or not candidate.ats_location.strip() or candidate.ats_title != candidate.hit_title
            or (vendor == "lever" and candidate.board_published_at)):
        return None
    job = listed_job(
        candidate, title=candidate.ats_title, company=candidate.ats_company, location=candidate.ats_location,
        body_text=text, apply_url=url, published=iso_vacancy_date(candidate.board_published_at), updated_at=None,
    )
    job.remote_text = clean_text(candidate.ats_remote_hint or candidate.ats_location)
    # A validated Lever application form is present. Ashby's listing links a separate application page.
    job.apply_available = vendor == "lever"
    return job


# A remote or mixed work mode can carry eligibility conditions that only the posting page supplies.
_AMBIGUOUS_WORKPLACE = REMOTE_HINT_TERMS.union(
    WORK_FROM_HOME_TERMS, STRONG_REMOTE_POSITIVE_TERMS, DISALLOWED_REMOTE_TERMS - ONSITE_TERMS,
)


def _onsite_ashby(candidate: CandidateUrl) -> bool:
    if not _onsite_label(candidate.ats_remote_hint):
        return False
    text = normalize_text(f"{candidate.ats_title}\n{candidate.ats_location}\n{candidate.board_text}")
    return not any(term in text for term in _AMBIGUOUS_WORKPLACE)


def board_listing_job(candidate: CandidateUrl, *, allow_fallback: bool = False) -> ExtractedJob | None:
    """Build a job from an eligible listing. Ashby normally needs the page's applicant restrictions."""
    vendor, _, board = candidate.source_key.partition(":")
    if vendor == "lever" or (allow_fallback and vendor == "ashby" and _onsite_ashby(candidate)):
        return _hosted_job(candidate, vendor, board)
    text = (candidate.board_text or "").strip()
    if (candidate.source_type != "ats_api" or not candidate.source_key.lower().startswith("greenhouse:")
            or len(text) < MIN_BOARD_TEXT_CHARS or not _greenhouse_hosted(candidate.board_posting_url)):
        return None
    job = listed_job(
        candidate, title=candidate.ats_title, company=candidate.ats_company, location=candidate.ats_location,
        body_text=text[:MAX_BOARD_TEXT_CHARS], apply_url=candidate.board_posting_url,
        published=candidate.board_published_at, updated_at=candidate.board_updated_at,
    )
    # Listed on the board right now: its apply form is open (the closed-phrase check still reads the text).
    job.apply_available = True
    return job


def _empty_page_text(value: str, title: str) -> bool:
    # Any other visible text could be a restriction, closure or challenge.
    if len(value) > max(SHELL_TEXT_LIMIT, len(title)):
        return False
    return not value.strip() or same_text(value, title) or script_placeholder(value)


def _same_empty_page(candidate: CandidateUrl, page: JobRawPage, job: ExtractedJob) -> bool:
    if (not candidate.board_text or candidate.matched_vendor not in _HOSTS or page.status_code != 200
            or page.final_url != candidate.board_posting_url or job.apply_url != page.final_url
            or (page.canonical_url and page.canonical_url != page.final_url)):
        return False
    # Do not parse a large Ashby page again when its body already supplied evidence.
    return (job.is_open_hint and not job.valid_through_expired and _empty_page_text(job.body_text, candidate.ats_title)
            and same_text(job.title, candidate.ats_title) and same_text(job.company, candidate.ats_company)
            and _empty_page_text(html_to_text(page.html), candidate.ats_title)
            and matches_empty_board_posting(page.html, page.final_url, candidate.ats_title, candidate.ats_company))


def recover_listing_body(candidate: CandidateUrl, page: JobRawPage, job: ExtractedJob) -> ExtractedJob:
    """Supply only an empty, same-posting page's body, keeping its own status, locations and other evidence."""
    if not _same_empty_page(candidate, page, job):
        return job
    vendor, _, board = candidate.source_key.partition(":")
    if vendor == "ashby" and job.applicant_locations.strip():
        listed = _hosted_job(candidate, vendor, board)  # keep restrictions already read from the matching page
    else:
        listed = board_listing_job(candidate, allow_fallback=True)
    if listed is None:
        return job
    recovered = job.model_copy(update={"body_text": listed.body_text})
    if not job.posting_date and listed.posting_date_verified:
        recovered.posting_date = listed.posting_date
        recovered.posting_date_verified = True
    return recovered
