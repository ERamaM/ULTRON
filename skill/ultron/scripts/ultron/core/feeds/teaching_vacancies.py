"""Read job postings from the Department for Education's Teaching Vacancies API."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from urllib.parse import SplitResult, parse_qs, urlsplit

from ultron.core.extractors.posting_date import iso_vacancy_date
from ultron.core.extractors.text import html_to_text
from ultron.core.text_clean import clean_text
from ultron.infra.http_errors import HttpError, RequestBudgetExceeded
from ultron.infra.net import URLRejected

HOST = "teaching-vacancies.service.gov.uk"
SOURCE_ID = "teaching_vacancies"
_API_PATH = "/api/v1/jobs.json"
_API_URL = f"https://{HOST}{_API_PATH}"
_DEFAULT_PAGES = 6
_MAX_PAGES = 20
_PAGE_SIZE = 100
_MAX_URL_CHARS = 2048
_MAX_DESCRIPTION_CHARS = 150_000


def _provider_url(value: object) -> SplitResult | None:
    if not isinstance(value, str) or len(value) > _MAX_URL_CHARS or "\\" in value:
        return None
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc.lower() != HOST or parsed.fragment:
        return None
    return parsed


def is_teaching_vacancy_url(value: object) -> bool:
    """Whether the URL belongs to an individual vacancy on the official service."""
    parsed = _provider_url(value)
    return parsed is not None and re.fullmatch(r"/jobs/[A-Za-z0-9][A-Za-z0-9_-]*/?", parsed.path) is not None


def _next_page(value: object, current: int) -> int | None:
    parsed = _provider_url(value)
    if parsed is None or parsed.path != _API_PATH:
        return None
    values = parse_qs(parsed.query, keep_blank_values=True).get("page", [])
    if len(values) != 1 or len(values[0]) > 2 or not (values[0].isascii() and values[0].isdigit()):
        return None
    page = int(values[0])
    return page if page == current + 1 else None


def _location(value: object) -> str:
    locations = value if isinstance(value, list) else [value]
    places = []
    for item in locations[:10]:
        address = item.get("address") if isinstance(item, dict) else None
        if isinstance(address, dict):
            parts = list(dict.fromkeys(part for key in ("addressLocality", "addressRegion")
                                       if (part := _text(address.get(key)))))
            if parts:
                if not any(part.casefold() == "england" for part in parts):
                    parts.append("England")
                places.append(", ".join(parts))
    return " | ".join(dict.fromkeys(places)) or "England"


def _text(value: object) -> str:
    return clean_text(value[:500]) if isinstance(value, str) else ""


def _row(item: object, *, track_revisions: bool) -> dict | None:
    if not isinstance(item, dict) or item.get("@type") != "JobPosting" or not is_teaching_vacancy_url(item.get("url")):
        return None
    title = _text(item.get("title"))
    description = item.get("description")
    body = html_to_text(description[:_MAX_DESCRIPTION_CHARS]) if isinstance(description, str) else ""
    if not title or not body:
        # A partial version can contradict a previous complete listing. Quick keeps only the
        # identity for its conflict check. Never expose a malformed row to a regular sweep.
        return {"url": item["url"], "title": ""} if track_revisions else None
    organisation = item.get("hiringOrganization")
    return {
        "title": title, "url": item["url"], "source": SOURCE_ID, "description": body,
        **({"description_truncated": True} if len(description) > _MAX_DESCRIPTION_CHARS else {}),
        "company_name": _text(organisation.get("name")) if isinstance(organisation, dict) else "",
        "location": _location(item.get("jobLocation")),
        "remote_hint": "Remote" if _text(item.get("jobLocationType")).casefold() == "telecommute" else "",
        "posted": iso_vacancy_date(item.get("datePosted")) or "",
        "valid_through": _text(item.get("validThrough")),
    }


def collect_teaching_vacancies(
    client, source: dict, timeout: int, *, on_page: Callable[[list[dict]], None] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Collect bounded same-endpoint pages, preserving completed pages when a later one fails."""
    if source.get("url") != _API_URL:
        raise ValueError("unexpected Teaching Vacancies API endpoint")
    rows: list[dict] = []
    page = 1
    for _ in range(max(1, min(int(source.get("max_pages", _DEFAULT_PAGES)), _MAX_PAGES))):
        url = _API_URL if page == 1 else f"{_API_URL}?page={page}"
        try:
            text = client.request_text(url, timeout=timeout, exact_host=HOST, follow_redirects=False, require_complete=True)
            payload = json.loads(text)
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list):
                raise TypeError("missing job list")
        except RequestBudgetExceeded as exc:
            if not rows:
                raise
            return rows, [{
                "url": url, "reason": "teaching_vacancies_budget_exhausted", "budget_scope": exc.scope,
            }]
        except (HttpError, URLRejected, TypeError, ValueError):
            return rows, [{"url": url, "reason": "teaching_vacancies_api_error"}]
        batch = [row for item in data[:_PAGE_SIZE]
                 if (row := _row(item, track_revisions=on_page is not None)) is not None]
        rows.extend(batch)
        if on_page:
            on_page(batch)
        links = payload.get("links")
        next_url = links.get("next") if isinstance(links, dict) else None
        if not next_url:
            break
        next_page = _next_page(next_url, page)
        if next_page is None:
            return rows, [{"url": url, "reason": "teaching_vacancies_invalid_paging"}]
        page = next_page
    return rows, []
