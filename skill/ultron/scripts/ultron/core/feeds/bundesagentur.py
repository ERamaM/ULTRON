"""The Bundesagentur für Arbeit job search (Jobsuche), the German public employment service's job board.

Employers in Germany post there directly, including many that use no ATS ULTRON reads (public bodies, mid-size
firms). Its REST API takes a role query and answers with postings in Germany; the posting page is a single-page
app, so a posting's description comes from the detail API instead. Both use the client id the service publishes
for its public API (``X-API-Key: jobboerse-jobsuche``), which is not a secret. Searches are only sent for a profile
whose home country is Germany.
"""

from __future__ import annotations

import base64
import re
from urllib.parse import urlencode, urlsplit

from ultron.core.models import ExtractedJob
from ultron.core.text_clean import clean_text

API_HOST = "rest.arbeitsagentur.de"
SITE_HOST = "www.arbeitsagentur.de"
HEADERS = {"X-API-Key": "jobboerse-jobsuche"}
GERMANY_NAMES = frozenset({"germany", "deutschland"})
PAGE_SIZE = 50
_SEARCH_PATH = "/jobboerse/jobsuche-service/pc/v6/jobs"
_DETAIL_PATH = "/jobboerse/jobsuche-service/pc/v4/jobdetails/"
# A reference number such as "15933-0065726786-S": digits, letters and dashes only.
_POSTING_PATH = re.compile(r"^/jobsuche/jobdetail/([A-Za-z0-9-]{5,40})/?$")


def search_url(query: str) -> str:
    """The search request for one role query: job offers (``angebotsart=1``), first page."""
    return f"https://{API_HOST}{_SEARCH_PATH}?{urlencode({'was': query, 'angebotsart': 1, 'size': PAGE_SIZE, 'page': 1})}"


def posting_url(reference: str) -> str:
    """The public posting page of a reference number."""
    return f"https://{SITE_HOST}/jobsuche/jobdetail/{reference}"


def posting_reference(url: str) -> str:
    """The reference number of a posting page URL, or ``""`` for any other URL."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != SITE_HOST:
        return ""
    match = _POSTING_PATH.match(parts.path or "")
    return match.group(1) if match else ""


def detail_url(reference: str) -> str:
    """The detail request of a reference number (the API takes it base64-encoded)."""
    token = base64.b64encode(reference.encode("ascii")).decode("ascii")
    return f"https://{API_HOST}{_DETAIL_PATH}{token}"


def _place(locations: object) -> str:
    """"Berlin, Deutschland" from the first location of a posting."""
    if not isinstance(locations, list) or not locations or not isinstance(locations[0], dict):
        return ""
    address = locations[0].get("adresse") if isinstance(locations[0].get("adresse"), dict) else {}
    parts = (address.get("ort"), str(address.get("land") or "").title())
    return ", ".join(clean_text(part) for part in parts if part)


def _published(item: dict) -> str:
    period = item.get("veroeffentlichungszeitraum")
    start = period.get("von") if isinstance(period, dict) else None
    return str(start or item.get("datumErsteVeroeffentlichung") or "")[:10]


def search_rows(payload: object) -> list[dict]:
    """Rows of a search answer, in the shape of the other role sources."""
    items = payload.get("ergebnisliste") if isinstance(payload, dict) else None
    rows = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        reference = str(item.get("referenznummer") or "")
        if not _POSTING_PATH.match(f"/jobsuche/jobdetail/{reference}"):
            continue
        rows.append({
            "title": clean_text(item.get("stellenangebotsTitel")), "company_name": clean_text(item.get("firma")),
            "url": posting_url(reference), "location": _place(item.get("stellenlokationen")), "description": "",
            "posted": _published(item), "source": "bundesagentur",
        })
    return rows


def job_from_detail(payload: object, url: str) -> ExtractedJob | None:
    """The posting a detail answer describes, or ``None`` when it has no title or description."""
    if not isinstance(payload, dict):
        return None
    title = clean_text(payload.get("stellenangebotsTitel"))
    body = str(payload.get("stellenangebotsBeschreibung") or "").strip()
    if not title or not body:
        return None
    published = _published(payload)
    return ExtractedJob(
        title=title, company=clean_text(payload.get("firma")), location=_place(payload.get("stellenlokationen")),
        body_text=body, apply_url=url, domain=SITE_HOST, posting_date=published or None,
        posting_date_verified=bool(published),
    )
