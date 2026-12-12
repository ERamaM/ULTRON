"""Opt-in reading of a bounded set of public vacancy documents in a Full extension."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from itertools import zip_longest
from urllib.parse import unquote, urlsplit

from ultron.core.discovery.employer_links import document_route
from ultron.core.extractors.notice import EMPLOYER_DOCUMENT, notice_job
from ultron.core.models import CandidateUrl
from ultron.core.privacy import redact
from ultron.cv import extract
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import HttpClient, URLRejected
from ultron.stages.expansion import first_party_site
from ultron.stages.fetch import PostingFetch
from ultron.stages.title_options import short_label

MAX_DOCUMENTS = 8
_MAX_BYTES = 2_500_000
_PAGE_LIMIT = 6
_CHAR_LIMIT = 18_000
_TIMEOUT = 8.0


def _document_site(item: CandidateUrl) -> bool:
    url = item.source_url
    parts = urlsplit(url)
    path = unquote(parts.path)
    if not first_party_site(url, item.company_hint) or url != item.normalized_url or parts.query or parts.fragment:
        return False
    if not path.isprintable() or any(ch in path for ch in ("\\", ";", "%", "?", "#")):
        return False
    return document_route(url)


def suggestions(documents: list[CandidateUrl]) -> list[dict]:
    """Rotate a short list of eligible links across sites without opening a single document."""
    groups: dict[str, list[dict]] = {}
    for item in documents:
        if not _document_site(item) or not short_label(item.hit_title) or not short_label(item.company_hint):
            continue
        group = groups.setdefault(item.domain, [])
        if len(group) < MAX_DOCUMENTS:
            group.append({
                "url": item.source_url, "title": item.hit_title, "company": item.company_hint, EMPLOYER_DOCUMENT: True,
            })
    return [lead for turn in zip_longest(*groups.values()) for lead in turn if lead is not None][:20]


def nomination(row: dict, item: CandidateUrl) -> CandidateUrl | str:
    """Require one exact, query-free employer link, with a meaningful title and a named employer."""
    if row[EMPLOYER_DOCUMENT] is not True or row.keys() - {EMPLOYER_DOCUMENT, "title", "company", "url"}:
        return "rejected"
    if not all(isinstance(row.get(field), str) and row[field].strip() and short_label(row[field])
               for field in ("title", "company")):
        return "rejected"
    if not _document_site(item):
        return "rejected"
    return item.model_copy(update={
        "source_type": EMPLOYER_DOCUMENT, "source_key": EMPLOYER_DOCUMENT, "source_label": "Employer job notice",
        "query_bucket": "extension", "ats_title": "", "ats_company": "",
    })


def _read_pages(pdf: bytes, deadline: float | None) -> str:
    seconds = min(_TIMEOUT, deadline - time.monotonic()) if deadline is not None else _TIMEOUT
    if seconds <= 0:
        raise RequestBudgetExceeded()
    pages, metadata = extract.subprocess_pdf_inspector(
        pdf, max_pages=_PAGE_LIMIT, max_chars=_CHAR_LIMIT, timeout_seconds=seconds,
    )
    if not pages or len(pages) != metadata.get("page_count") or not all(page.strip() for page in pages):
        return ""
    # No PDF metadata or binary is retained. The original source remains the contact reference.
    lines = "\n".join(pages).splitlines()
    return redact("\n".join(" ".join("[contact]" if "@" in word else word for word in line.split()) for line in lines))


def read_notice(item: CandidateUrl, client: HttpClient) -> PostingFetch:
    """Parse only the nominated PDF, after the extension's shared access and robots checks."""
    url = item.normalized_url
    try:
        pdf = client.request_pdf(url, max_bytes=_MAX_BYTES)
        text = _read_pages(pdf, client.deadline)
    except VendorBlocked:
        raise
    except HostBlocked:
        return PostingFetch(error={"url": url, "error": "host_blocked"})
    except HttpError as exc:
        return PostingFetch(error={"url": url, "error": "document_unavailable", "status": exc.status_code})
    except URLRejected:
        return PostingFetch(error={"url": url, "error": "url_rejected"})
    except extract.CvExtractionError as exc:
        reason = "dependency_missing" if exc.code == "dependency_missing" else "unreadable"
        return PostingFetch(error={"url": url, "error": f"document_{reason}"})
    job = notice_job(item, text, today=datetime.now(UTC).date())
    if not job:
        return PostingFetch(error={"url": url, "error": "document_not_confirmed"})
    return PostingFetch(job=job, final_url=url)
