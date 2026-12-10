"""Himalayas postings built from its search API, for the jobs whose only link is their Himalayas page.

The Himalayas search API gives each job's whole text, and as its ``applicationLink`` usually the job's own page
on Himalayas. That page sits behind a browser challenge and links to no employer posting ULTRON could read, so
``discover feeds`` keeps the API's text on the candidate (the board-listing fields of ``stages.board_listing``)
and ``fetch`` builds the job from it with no request. Listed by the API right now, the posting counts as open.

Only such feed candidates skip the ATS allowlist: a web find on the same Himalayas page is still discarded, and
every row keeps Himalayas' credit and its application link unchanged, as its terms ask. When the employer's own
board in the same run lists the job, the feed copy is dropped before evaluation (``employer_copies``): the
employer's posting, with its own location, takes the evaluation slot. Himalayas lists only remote jobs, so such a
posting's work mode is remote (``himalayas.WORK_MODE``) and its place list is only its location.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace

from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.attribution import credited_source
from ultron.core.feeds.himalayas import WORK_MODE
from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.seeds.naming import core_company_words
from ultron.stages.board_listing import MAX_BOARD_TEXT_CHARS, MIN_BOARD_TEXT_CHARS, listed_job

HIMALAYAS = "Himalayas"
FEED_SOURCE_PREFIX = "feed:"
# What a job feed appends to the employer's title: "Revenue Accounting Manager - Software Industry, IFRS 15".
_TITLE_QUALIFIER_SEPARATORS = (" - ", ", ", ": ", " | ")
# A title of one word ("Manager") is too generic to claim another posting through a qualifier.
_MIN_QUALIFIED_TITLE_WORDS = 2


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
    # Himalayas lists only remote jobs: its place list is where the job is open to (the location), not a work mode.
    job.remote_text = WORK_MODE
    return job


def _same_company(feed_words: list[str], employer_words: list[str]) -> bool:
    """One company name is the other's leading words ("Xentral ERP Software" and "Xentral")."""
    shorter, longer = sorted((feed_words, employer_words), key=len)
    return bool(shorter) and longer[: len(shorter)] == shorter


def _same_title(feed_title: str, employer_title: str) -> bool:
    """Equal normalized titles, or one is the other plus a qualifier after a separator."""
    if not feed_title or not employer_title:
        return False
    if feed_title == employer_title:
        return True
    shorter, longer = sorted((feed_title, employer_title), key=len)
    return len(shorter.split()) >= _MIN_QUALIFIED_TITLE_WORDS and any(
        longer.startswith(shorter + separator) for separator in _TITLE_QUALIFIER_SEPARATORS
    )


def _role_key(row: dict) -> tuple[list[str], str]:
    job = row.get("job") or {}
    return core_company_words(str(job.get("company") or "")), normalize_title_for_dedup(str(job.get("title") or ""))


def employer_copies(rows: Sequence[dict]) -> dict[int, str]:
    """Positions of the feed-listing rows whose employer's own posting is among ``rows``, with its identity key.

    A Himalayas feed listing (``is_feed_listing``) is a copy when a vendor-API posting (``source_type`` ``ats_api``)
    names the same company and the same title, up to a qualifier the feed appended. The employer's posting wins.
    """
    employer = [(index, *_role_key(row)) for index, row in enumerate(rows)
                if (row.get("candidate") or {}).get("source_type") == "ats_api"]
    copies: dict[int, str] = {}
    for index, row in enumerate(rows):
        if not is_feed_listing(row.get("candidate") or {}, str((row.get("job") or {}).get("domain") or "")):
            continue
        company, title = _role_key(row)
        match = next((other for other, words, other_title in employer
                      if _same_company(company, words) and _same_title(title, other_title)), None)
        if match is not None:
            copies[index] = str(rows[match].get("identity_key") or "")
    return copies
