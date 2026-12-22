"""Postings of career sites built on Phenom, read from the job record their pages embed.

Every page of these sites, open or not, carries hidden notices ("the job you are trying to apply for has been filled")
that a script shows for a removed posting. The page text therefore says nothing about whether the posting is open; the
embedded search result does: one hit holds the live job, no hit means that it was removed.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from ultron.core.extractors.text import html_to_text
from ultron.core.models import ExtractedJob
from ultron.core.text_clean import clean_text

BODY_LIMIT = 30000
MAX_PLACES = 10
_PLATFORM = "phApp"
_DETAIL = re.compile(r'"jobDetail":\s{0,5}(?=\{)')
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def job_detail(html: str) -> dict[str, Any] | None:
    """The page's embedded ``jobDetail`` result, or ``None`` when the page is not a Phenom job page."""
    if _PLATFORM not in html or (match := _DETAIL.search(html)) is None:
        return None
    try:
        detail, _end = json.JSONDecoder().raw_decode(html, match.end())
    except (ValueError, RecursionError):
        return None
    return detail if isinstance(detail, dict) and detail.get("status") == 200 else None


def is_removed(detail: dict[str, Any]) -> bool:
    """Whether the site answered that it no longer holds the posting."""
    return detail.get("hits") == 0


def _places(record: dict[str, Any]) -> str:
    listed = record.get("multi_location")
    places = [clean_text(record.get("location") or record.get("cityStateCountry"))]
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, dict):
            places.append(clean_text(item.get("location") or item.get("cityStateCountry")))
    return " | ".join(list(dict.fromkeys(place for place in places if place))[:MAX_PLACES])


def phenom_job(detail: dict[str, Any], url: str, *, company_hint: str = "") -> ExtractedJob | None:
    """The live posting of ``detail``, or ``None`` when its record lacks a title or a description."""
    data = detail.get("data")
    record = data.get("job") if isinstance(data, dict) else None
    if not isinstance(record, dict):
        return None
    title, body = clean_text(record.get("title")), html_to_text(str(record.get("description") or ""))
    if not title or not body.strip():
        return None
    remote = record.get("remote")
    posted = _DAY.match(str(record.get("postedDate") or ""))
    return ExtractedJob(
        apply_url=url, domain=(urlsplit(url).hostname or "").lower(), title=title,
        company=clean_text(record.get("companyName") or record.get("company")) or company_hint,
        location=_places(record), remote_text=clean_text(remote) if isinstance(remote, str) else "",
        body_text=body[:BODY_LIMIT], apply_available=bool(record.get("applyUrl")),
        posting_date=posted.group(0) if posted else None, posting_date_verified=posted is not None,
    )
