"""Pinpoint public postings API client (``postings.json``, else the board page)."""

from __future__ import annotations

import logging

from ultron.core.ats.clients.base import (
    UNCHECKED_ERRORS,
    AtsHTTPClient,
    AtsPosting,
    locator_url,
    parse_card_listings,
)
from ultron.infra.http_errors import HttpError

logger = logging.getLogger(__name__)


def _location(value: object) -> str:
    """``postings.json`` gives the location as an object (city, then country or region name)."""
    if isinstance(value, dict):
        parts = (str(value.get("city") or "").strip(), str(value.get("name") or "").strip())
        return ", ".join(dict.fromkeys(part for part in parts if part))
    return str(value or "").strip()


def _api_postings(jobs: list, host: str) -> list[AtsPosting]:
    out: list[AtsPosting] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title = str(job.get("title") or job.get("name") or "").strip()
        apply_url = str(job.get("url") or job.get("apply_url") or "").strip()
        if not apply_url and str(job.get("path") or "").startswith("/"):
            apply_url = locator_url(host, str(job["path"]))
        if title and apply_url:
            out.append(AtsPosting(title=title, apply_url=apply_url, location=_location(job.get("location")),
                                  remote_hint=str(job.get("workplace_type_text") or "").strip(), raw_payload=job))
    return out


def fetch_pinpoint_jobs(
    board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient
) -> list[AtsPosting]:
    """Fetch open postings from a Pinpoint career board: its ``postings.json`` API, else the board page."""
    fetch_text = client.request_text
    host = f"{board_identifier}.pinpointhq.com"
    # ``/api/jobs`` answers 404 on every board now; ``postings.json`` serves ``{"data": [...]}`` (issue #176).
    api_url = locator_url(host, "postings.json")
    try:
        payload = client.request_json(api_url, timeout=timeout)
    except UNCHECKED_ERRORS:
        raise
    except HttpError as exc:
        if exc.status_code == 404:
            raise
        logger.warning("pinpoint api fetch failed board=%s err=%s; falling back to HTML scraping",
                       board_identifier, exc)
        payload = None
    except Exception as exc:
        logger.warning("pinpoint api fetch failed board=%s err=%s; falling back to HTML scraping",
                       board_identifier, exc)
        payload = None
    if isinstance(payload, dict):
        jobs = payload.get("data", payload.get("jobs"))
    else:
        jobs = payload
    if isinstance(jobs, list):
        out = _api_postings(jobs, host)
        if out:
            return out

    html = fetch_text(locator_url(f"{board_identifier}.pinpointhq.com"), timeout=timeout)
    out = []
    for listing in parse_card_listings(html, "posting-card__title"):
        apply_url = listing["href"]
        if not apply_url.startswith(("http://", "https://")):
            apply_url = locator_url(f"{board_identifier}.pinpointhq.com", apply_url)
        out.append(
            AtsPosting(
                title=listing["title"],
                apply_url=apply_url,
            )
        )
    return out
