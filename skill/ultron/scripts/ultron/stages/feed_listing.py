"""Himalayas postings built from its search API, for the jobs whose only link is their Himalayas page.

The Himalayas search API gives each job's whole text, and as its ``applicationLink`` usually the job's own page
on Himalayas. That page sits behind a browser challenge and links to no employer posting ULTRON could read, so
``discover feeds`` keeps the API's text on the candidate (the board-listing fields of ``stages.board_listing``)
and ``fetch`` builds the job from it with no request. Listed by the API right now, the posting counts as open.

Only such feed candidates skip the ATS allowlist: a web find on the same Himalayas page is still discarded, and
every row keeps Himalayas' credit and its application link unchanged, as its terms ask.
"""

from __future__ import annotations

from types import SimpleNamespace

from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.attribution import credited_source
from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.stages.board_listing import MAX_BOARD_TEXT_CHARS, MIN_BOARD_TEXT_CHARS, listed_job

HIMALAYAS = "Himalayas"
FEED_SOURCE_PREFIX = "feed:"


def _on_himalayas(url: object) -> bool:
    return credited_source(url) == HIMALAYAS


def listing_fields(row: dict, posting: SimpleNamespace) -> dict[str, str]:
    """Candidate fields that let ``fetch`` build a feed posting whose link is its Himalayas page ({} otherwise).

    The row needs the API's full description (``full_description``) and a usable text (``MIN_BOARD_TEXT_CHARS``):
    an excerpt is a teaser, not a posting body, however long it is.
    """
    link = posting.apply_url.strip()
    text = str(row.get("description") or "").strip()
    if not _on_himalayas(link) or row.get("full_description") is not True or len(text) < MIN_BOARD_TEXT_CHARS:
        return {}
    return {
        "board_text": text[:MAX_BOARD_TEXT_CHARS],
        "board_posting_url": normalize_url(link),
        "board_published_at": str(row.get("posted") or "").strip(),
        # Himalayas asks for its application link exactly as given, even when it is its own page.
        "application_url": link,
    }


def is_feed_listing(candidate: dict, job_domain: str) -> bool:
    """Whether a posting row came from a feed listing on Himalayas and its job still lives there."""
    return (str(candidate.get("source_type") or "").startswith(FEED_SOURCE_PREFIX)
            and _on_himalayas(candidate.get("listing_url")) and credited_source(f"https://{job_domain}/") == HIMALAYAS)


def feed_listing_job(candidate: CandidateUrl) -> ExtractedJob | None:
    """The job of a feed candidate whose Himalayas listing carried a usable text, built without a request."""
    text = (candidate.board_text or "").strip()
    if (not candidate.source_type.startswith(FEED_SOURCE_PREFIX) or len(text) < MIN_BOARD_TEXT_CHARS
            or not _on_himalayas(candidate.board_posting_url)):
        return None
    job = listed_job(
        candidate, title=candidate.ats_title, company=candidate.ats_company, location=candidate.ats_location,
        body_text=text[:MAX_BOARD_TEXT_CHARS], apply_url=candidate.board_posting_url,
        published=candidate.board_published_at, updated_at=None,
    )
    job.domain = domain_of(job.apply_url)
    job.apply_available = True
    return job
