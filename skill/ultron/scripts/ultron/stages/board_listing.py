"""Greenhouse postings read from their board listing, so ``fetch`` needs no request for them.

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

from urllib.parse import urlsplit

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.ats.vendors import domain_matches
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.core.text_clean import clean_text

# The posting text limit the page extractor and the geography and language rules apply.
MAX_BOARD_TEXT_CHARS = 30_000
# Shorter listing text is not a usable posting body: such a row is fetched like any other.
MIN_BOARD_TEXT_CHARS = 80
# Candidate fields that only carry listing data to ``fetch``; the posting's job holds them afterwards.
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


def board_listing_fields(vendor: str, posting: AtsPosting) -> dict[str, str]:
    """The candidate fields that let ``fetch`` build a Greenhouse board posting without a request ({} otherwise)."""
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


def board_listing_job(candidate: CandidateUrl) -> ExtractedJob | None:
    """The job of a Greenhouse board candidate whose listing carried a usable text, built without a request.

    ``None`` for any other candidate (web finds, other vendors, listings without text): those are fetched.
    """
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
