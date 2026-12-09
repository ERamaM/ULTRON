"""Public job APIs that take a role query: what ``ultron search`` asks beyond the boards ULTRON knows.

Keyless sources (Remotive, Himalayas, Jobicy) accept a keyword. Himalayas is read deeper than the others: more role
terms and more 20-job pages per term (``max_terms``, ``max_pages``), within ``max_requests`` page requests per
search, well under its limit of 20 a minute. The keyed source (Adzuna) is used only when the user
sets its keys in the environment (and ``ADZUNA_COUNTRY``, such as ``es`` or ``gb``, when Adzuna does
not serve the profile's home country). Every row keeps its source's label and its own posting link, as the sources' terms ask. The caller caches
responses for ``ttl_hours`` and holds each source to its request limits. API keys are never put in error records.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

from ultron.core.discovery.localization_data import COUNTRY_CODES
from ultron.core.feeds.himalayas import himalayas_job_fields, himalayas_jobs
from ultron.core.text_clean import clean_text

ADZUNA_COUNTRIES = frozenset({"gb", "us", "at", "au", "be", "br", "ca", "ch", "de", "es", "fr", "in", "it", "mx",
                              "nl", "nz", "pl", "sg", "za"})
PAGE_SIZE = 50
HIMALAYAS_PAGE_SIZE = 20  # its search API answers 20 jobs a page, whatever limit is asked


@dataclass(frozen=True)
class SourceRequest:
    """One request to a role source: its URL and the host it may reach."""

    url: str
    host: str


@dataclass(frozen=True)
class RoleSource:
    """A public job API that takes a role query; its JSON answer is read with ``parse(payload)``.

    ``build(term, country)`` makes the first page's request; a paged source (``max_pages`` over 1) also takes
    ``build(term, country, page)`` and says with ``more(payload)`` whether a page after this one holds jobs. A search
    sends at most ``max_requests`` page requests to the source, for its first ``max_terms`` role terms.
    """

    name: str
    label: str
    ttl_hours: float
    keyed: bool
    build: Callable[..., SourceRequest | None]
    parse: Callable[[object], list[dict]]
    max_terms: int = 3
    max_pages: int = 1
    max_requests: int = 3
    more: Callable[[object], bool] = lambda _payload: False  # one page per term unless the source says otherwise


def _row(source: str, title, company, url, location="", description="", posted="") -> dict | None:
    link = str(url or "").strip()
    if not link.startswith(("https://", "http://")):
        return None
    return {"title": clean_text(title), "company_name": clean_text(company), "url": link,
            "location": clean_text(location), "description": clean_text(description)[:2000],
            "posted": str(posted or "")[:10], "source": source}


def _jobs(payload: object, key: str = "jobs") -> list[dict]:
    items = payload.get(key) if isinstance(payload, dict) else payload
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _remotive_request(query: str, _country: str) -> SourceRequest:
    params = urlencode({"search": query, "limit": PAGE_SIZE})
    return SourceRequest(f"https://remotive.com/api/remote-jobs?{params}", "remotive.com")


def _remotive_rows(payload: object) -> list[dict]:
    return [r for item in _jobs(payload) if (r := _row(
        "remotive", item.get("title"), item.get("company_name"), item.get("url"),
        item.get("candidate_required_location"), item.get("description"), item.get("publication_date")))]


def _himalayas_request(query: str, country: str, page: int = 1) -> SourceRequest:
    # Himalayas filters by the country a remote job is open to, by name ("spain", "united kingdom"). That filter
    # keeps the jobs open worldwide and region-wide (a "Europe" job lists every European country); it takes no
    # region ("country=Europe" is refused), so one home-country search covers a Remote EU/Europe/EMEA scope.
    params = {"q": query, "page": page, **({"country": country} if country else {})}
    return SourceRequest(f"https://himalayas.app/jobs/api/search?{urlencode(params)}", "himalayas.app")


def _himalayas_more(payload: object) -> bool:
    """Whether a Himalayas search page was full and its ``totalCount`` reaches past it."""
    if not isinstance(payload, dict) or len(himalayas_jobs(payload)) < HIMALAYAS_PAGE_SIZE:
        return False
    offset, total = payload.get("offset"), payload.get("totalCount")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (offset, total)):
        return True  # a full page without counts: the next page may hold more
    return offset + HIMALAYAS_PAGE_SIZE < total


def _himalayas_rows(payload: object) -> list[dict]:
    rows = []
    for fields in filter(None, map(himalayas_job_fields, himalayas_jobs(payload))):
        if r := _row("himalayas", fields["title"], fields["company_name"], fields["url"],
                     fields["location"] or "Worldwide", fields["description"], fields["posted"]):
            # The terms ask for ``applicationLink`` unchanged and a visible link to the posting on Himalayas.
            if fields.get("listing_url"):
                r["listing_url"] = fields["listing_url"]
            rows.append(r)
    return rows


def _jobicy_request(query: str, _country: str) -> SourceRequest:
    return SourceRequest(f"https://jobicy.com/api/jobs?{urlencode({'tag': query, 'count': PAGE_SIZE})}", "jobicy.com")


def _jobicy_rows(payload: object) -> list[dict]:
    return [r for item in _jobs(payload) if (r := _row(
        "jobicy", item.get("jobTitle"), item.get("companyName"), item.get("url"), item.get("jobGeo"),
        item.get("jobExcerpt") or item.get("jobDescription"), item.get("pubDate")))]


def adzuna_country_code(country: str) -> str:
    """Adzuna's code for the home country (a code or a name), else the ``ADZUNA_COUNTRY`` setting, else ``""``."""
    for value in (country, os.environ.get("ADZUNA_COUNTRY", "")):
        code = COUNTRY_CODES.get((value or "").strip().lower(), (value or "").strip().lower())
        if code in ADZUNA_COUNTRIES:
            return code
    return ""


def _adzuna_request(query: str, country: str) -> SourceRequest | None:
    app_id, app_key = os.environ.get("ADZUNA_APP_ID", ""), os.environ.get("ADZUNA_APP_KEY", "")
    country = adzuna_country_code(country)
    if not app_id or not app_key or not country:
        return None
    params = urlencode({"app_id": app_id, "app_key": app_key, "what": query, "results_per_page": PAGE_SIZE})
    return SourceRequest(f"https://api.adzuna.com/v1/api/jobs/{country}/search/1?{params}", "api.adzuna.com")


def _adzuna_rows(payload: object) -> list[dict]:
    rows = []
    for item in _jobs(payload, "results"):
        company = item.get("company") if isinstance(item.get("company"), dict) else {}
        place = item.get("location") if isinstance(item.get("location"), dict) else {}
        if r := _row("adzuna", item.get("title"), company.get("display_name"), item.get("redirect_url"),
                     place.get("display_name"), item.get("description"), item.get("created")):
            rows.append(r)
    return rows


SOURCES: tuple[RoleSource, ...] = (
    RoleSource("remotive", "Remotive", 6.0, False, _remotive_request, _remotive_rows),
    # 6 terms x 3 pages, cut to 15 page requests: 5 of Himalayas' 20 a minute stay free for another search.
    RoleSource("himalayas", "Himalayas", 1.0, False, _himalayas_request, _himalayas_rows,
               max_terms=6, max_pages=3, max_requests=15, more=_himalayas_more),
    RoleSource("jobicy", "Jobicy", 1.0, False, _jobicy_request, _jobicy_rows),
    RoleSource("adzuna", "Adzuna", 1.0, True, _adzuna_request, _adzuna_rows),
)
