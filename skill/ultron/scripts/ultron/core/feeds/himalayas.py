"""Himalayas job fields, shared by its bundled feed and its role search so both keep the links its terms ask for.

Himalayas asks for its ``applicationLink`` unchanged and a visible link to the posting on Himalayas (``guid``).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from ultron.core.discovery.url_filter import normalize_url
from ultron.core.extractors.text import html_to_text
from ultron.core.feeds.attribution import listing_url

# Himalayas is a remote job board: every job it lists is remote, open to the places it names (its search filters by
# the country "a remote job is open to"). This is the work mode of a posting built from its listing.
WORK_MODE = "Remote"
# Where a Himalayas job carries its application link, in order of preference; ``guid`` (its Himalayas page) last.
URL_FIELDS = ("applicationLink", "url", "applyUrl", "applicationUrl", "guid")


def same_job_links(application: str, listing: object) -> bool:
    """Bind the unmodified application URL to the API's credited, provider-hosted job page."""
    if not isinstance(listing, str):
        return False
    for url in (application, listing):
        if not url.startswith("https://himalayas.app/") or len(url) > 2048 or "\\" in url or "#" in url:
            return False
        if any(ord(c) <= 32 or ord(c) == 127 for c in url):
            return False
        if not re.fullmatch(r"/companies/[\w-]+/jobs/[\w-]+/?", urlsplit(url).path):
            return False
    return normalize_url(application) == normalize_url(listing)


def _text(value: object) -> str:
    return str(value or "").strip()


def _company(item: dict) -> str:
    name = _text(item.get("companyName") or item.get("company_name"))
    company = item.get("company")
    if name or not company:
        return name
    return _text(company.get("name")) if isinstance(company, dict) else _text(company)


def _location(item: dict) -> str:
    places = item.get("locationRestrictions")
    if isinstance(places, list):
        return ", ".join(_text(place) for place in places if _text(place))
    return _text(places or item.get("location"))


def _date(value: object, *, deadline: bool = False) -> str:
    if deadline and isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 11:
        value = int(value)
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            moment = datetime.fromtimestamp(value, UTC)
            return moment.isoformat() if deadline else moment.date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    return _text(value) if deadline else _text(value)[:10]


def _description(item: dict) -> tuple[str, bool]:
    """The job's text and whether it is the full one: its HTML ``description`` as plain text, else its ``excerpt``."""
    if full := html_to_text(_text(item.get("description"))):
        return full, True
    return _text(item.get("excerpt")), False


def himalayas_job_fields(item: dict) -> dict | None:
    """One Himalayas job's fields (``url`` is its application link as given), or ``None`` without a link.

    ``listing_url`` is the job's page on Himalayas when it has one; ``description`` is the job's text, one line per
    block, and ``full_description`` says whether the API gave its full text (``False``: only its one-line excerpt).
    """
    url = next((link for field in URL_FIELDS if (link := _text(item.get(field)))), "")
    if not url:
        return None
    description, full = _description(item)
    fields = {"title": _text(item.get("title") or item.get("jobTitle")), "company_name": _company(item), "url": url,
              "location": _location(item), "description": description, "full_description": full,
              "posted": _date(item.get("pubDate")), "valid_through": _date(item.get("expiryDate"), deadline=True)}
    if listing := listing_url(item.get("guid")):
        fields["listing_url"] = listing
    return fields


def himalayas_jobs(payload: object) -> list[dict]:
    """The job objects of a Himalayas payload (``{"jobs": [...]}`` or a bare list)."""
    items = payload.get("jobs") if isinstance(payload, dict) else payload
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def rows_from_himalayas_payload(payload: dict | list) -> list[dict]:
    """Parse a Himalayas feed payload into feed rows that keep its application link and its listing."""
    rows: list[dict] = []
    for fields in filter(None, map(himalayas_job_fields, himalayas_jobs(payload))):
        row = {"title": fields["title"], "company_name": fields["company_name"], "url": fields["url"],
               "source": "himalayas"}
        for key in ("location", "listing_url"):
            if fields.get(key):
                row[key] = fields[key]
        rows.append(row)
    return rows
