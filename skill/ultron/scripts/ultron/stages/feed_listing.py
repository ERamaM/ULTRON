"""Postings built directly from the Himalayas and Teaching Vacancies APIs.

The Himalayas search API gives each job's whole text, and as its ``applicationLink`` usually the job's own page
on Himalayas. That page sits behind a browser challenge and links to no employer posting ULTRON could read, so
``discover feeds`` keeps the API's text on the candidate (the board-listing fields of ``stages.board_listing``)
and ``fetch`` builds the job from it with no request. Listed by the API right now, the posting counts as open.

Only Himalayas API listings skip the ATS allowlist for that site. A Himalayas web find is discarded, and
every row keeps Himalayas' credit and its application link unchanged, as its terms ask. When the employer's own
board in the same run lists the job, the feed copy is dropped before evaluation (``employer_copies``): the
employer's posting, with its own location, takes the evaluation slot. Himalayas lists only remote jobs, so such a
posting's work mode is remote (``himalayas.WORK_MODE``) and its place list is only its location.

Teaching Vacancies supplies the description and deadline for every posting. Fetch uses those fields instead
of requesting the public vacancy page, and the same filter checks the deadline before the ATS allowlist.

The public employer-board index (``core.feeds.open_index``) supplies the text of postings whose page needs a browser.
Every other posting it names is read on the employer's site, which also shows whether it is still open.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace

from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.extractors.jsonld import valid_through_expired
from ultron.core.extractors.location_labels import explicit_work_location
from ultron.core.feeds.attribution import credited_source
from ultron.core.feeds.himalayas import WORK_MODE
from ultron.core.feeds.open_index import SOURCE_ID as OPEN_INDEX
from ultron.core.feeds.teaching_vacancies import HOST as TEACHING_VACANCIES_HOST
from ultron.core.feeds.teaching_vacancies import SOURCE_ID as TEACHING_VACANCIES
from ultron.core.feeds.teaching_vacancies import is_teaching_vacancy_url
from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.core.rules.geography import listed_countries
from ultron.seeds.naming import core_company_words
from ultron.stages.board_listing import MAX_BOARD_TEXT_CHARS, MIN_BOARD_TEXT_CHARS, listed_job

HIMALAYAS = "Himalayas"
FEED_SOURCE_PREFIX = "feed:"
_TEACHING_VACANCIES_SOURCE_TYPE = FEED_SOURCE_PREFIX + TEACHING_VACANCIES
# What a job feed appends to the employer's title: "Revenue Accounting Manager - Software Industry, IFRS 15".
_TITLE_QUALIFIER_SEPARATORS = (" - ", ", ", ": ", " | ")
# A title of one word ("Manager") is too generic to claim another posting through a qualifier.
_MIN_QUALIFIED_TITLE_WORDS = 2


def _on_himalayas(url: object) -> bool:
    return credited_source(url) == HIMALAYAS


def listing_fields(row: dict, posting: SimpleNamespace, *, source_id: str) -> dict[str, str]:
    """Candidate fields that let ``fetch`` build a job from its API listing (empty if unsupported)."""
    link = posting.apply_url.strip()
    text = str(row.get("description") or "").strip()
    if source_id == TEACHING_VACANCIES and is_teaching_vacancy_url(link) and text:
        return {
            "board_text": text[:MAX_BOARD_TEXT_CHARS],
            "board_posting_url": normalize_url(link),
            "board_published_at": str(row.get("posted") or ""),
            "feed_valid_through": str(row.get("valid_through") or ""),
        }
    if source_id == OPEN_INDEX and len(text) >= MIN_BOARD_TEXT_CHARS:
        return {
            "board_text": text[:MAX_BOARD_TEXT_CHARS],
            "board_posting_url": normalize_url(link),
            "board_published_at": str(row.get("posted") or ""),
            "feed_valid_through": str(row.get("valid_through") or ""),
        }
    # A Himalayas excerpt alone is not a full posting description.
    if not _on_himalayas(link) or row.get("full_description") is not True or len(text) < MIN_BOARD_TEXT_CHARS:
        return {}
    return {
        "board_text": text[:MAX_BOARD_TEXT_CHARS],
        "board_posting_url": normalize_url(link),
        "board_published_at": str(row.get("posted") or "").strip(),
        # Himalayas asks for its application link exactly as given, even when it is its own page.
        "application_url": link,
        "feed_valid_through": str(row.get("valid_through") or ""),
    }


def _is_himalayas_listing(source_type: str, url: object) -> bool:
    return source_type.startswith(FEED_SOURCE_PREFIX) and _on_himalayas(url)


def _is_teaching_vacancies_listing(source_type: str, url: object) -> bool:
    return source_type == _TEACHING_VACANCIES_SOURCE_TYPE and is_teaching_vacancy_url(url)


def is_feed_listing(candidate: dict, job_domain: str) -> bool:
    """Whether a job came from an approved API listing and remains on its provider's domain."""
    source = str(candidate.get("source_type") or "")
    listing = candidate.get("listing_url")
    if source == FEED_SOURCE_PREFIX + OPEN_INDEX:
        # The index only lists postings on the employer's own board or site, so the posting must still be there.
        return bool(job_domain) and job_domain == candidate.get("domain")
    return ((_is_himalayas_listing(source, listing) and _on_himalayas(f"https://{job_domain}/"))
            or (_is_teaching_vacancies_listing(source, listing) and job_domain == TEACHING_VACANCIES_HOST))


def feed_listing_job(candidate: CandidateUrl) -> ExtractedJob | None:
    """Build a job from the full API listing without requesting the provider's page."""
    text = (candidate.board_text or "").strip()
    source, url = candidate.source_type, candidate.board_posting_url
    himalayas = _is_himalayas_listing(source, url) and len(text) >= MIN_BOARD_TEXT_CHARS
    teaching = _is_teaching_vacancies_listing(source, url) and bool(text)
    indexed = source == FEED_SOURCE_PREFIX + OPEN_INDEX and len(text) >= MIN_BOARD_TEXT_CHARS
    if not (himalayas or teaching or indexed):
        return None
    job = listed_job(
        candidate, title=candidate.ats_title, company=candidate.ats_company, location=candidate.ats_location,
        body_text=text[:MAX_BOARD_TEXT_CHARS], apply_url=candidate.board_posting_url,
        published=candidate.board_published_at, updated_at=None,
    )
    job.domain = domain_of(job.apply_url)
    # Himalayas lists only remote jobs: its place list is where the job is open to (the location), not a work mode.
    job.remote_text = WORK_MODE if himalayas else candidate.ats_remote_hint
    if (
        himalayas and (location := explicit_work_location(text[:MAX_BOARD_TEXT_CHARS]))
        and location.casefold() != job.location.casefold() and listed_countries(location)
    ):
        # The feed's original estimate stays on candidate.ats_location, outside applicant restrictions.
        job.location = location
    job.valid_through_expired = valid_through_expired(candidate.feed_valid_through)
    job.apply_available = not job.valid_through_expired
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
        candidate = row.get("candidate") or {}
        if not _is_himalayas_listing(str(candidate.get("source_type") or ""), candidate.get("listing_url")):
            continue
        if not _on_himalayas(f"https://{(row.get('job') or {}).get('domain', '')}/"):
            continue
        company, title = _role_key(row)
        match = next((other for other, words, other_title in employer
                      if _same_company(company, words) and _same_title(title, other_title)), None)
        if match is not None:
            copies[index] = str(rows[match].get("identity_key") or "")
    return copies
