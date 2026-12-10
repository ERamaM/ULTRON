"""Factorial public job-board API client."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ultron.core.ats.clients.base import (
    UNCHECKED_ERRORS,
    AtsHTTPClient,
    AtsPosting,
    locator_url,
    parse_card_listings,
)
from ultron.core.ats.vendors import VENDOR_DATA_BY_NAME, domain_matches
from ultron.infra.http_errors import HttpError

logger = logging.getLogger(__name__)


def fetch_factorial_jobs(
    board_identifier: str, timeout: int = 20, *, client: AtsHTTPClient
) -> list[AtsPosting]:
    """Fetch open postings from a Factorial careers site, then the legacy jobs API and page."""
    fetch_json = client.request_json
    fetch_text = client.request_text
    site = careers_site_url(board_identifier)
    if site and (listed := _careers_site_postings(site, fetch_text, timeout)) is not None:
        return listed
    api_url = locator_url("jobs.factorialhr.com", board_identifier, "api", "jobs")
    try:
        payload = fetch_json(api_url, timeout=timeout)
    except UNCHECKED_ERRORS:
        raise
    except Exception as exc:
        # A 404 is the usual answer for a guessed board name: not worth a warning on every guess.
        log = logger.debug if isinstance(exc, HttpError) and exc.status_code == 404 else logger.warning
        log("factorial api fetch failed board=%s err=%s; falling back to HTML scraping", board_identifier, exc)
        payload = None
    if isinstance(payload, dict):
        jobs = payload.get("jobs", [])
    elif isinstance(payload, list):
        jobs = payload
    else:
        jobs = []
    out: list[AtsPosting] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        title = str(job.get("title") or job.get("name") or "").strip()
        apply_url = str(job.get("url") or job.get("apply_url") or "").strip()
        location = str(job.get("location") or "").strip()
        if title and apply_url:
            out.append(AtsPosting(title=title, apply_url=apply_url, location=location, raw_payload=job))
    if out:
        return out

    html = fetch_text(locator_url("jobs.factorialhr.com", board_identifier), timeout=timeout)
    for listing in parse_card_listings(html, "job-card__title"):
        apply_url = listing["href"]
        if not apply_url.startswith(("http://", "https://")):
            apply_url = locator_url("jobs.factorialhr.com", apply_url)
        out.append(
            AtsPosting(
                title=listing["title"],
                apply_url=apply_url,
            )
        )
    return out


_SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def careers_site_url(board_identifier: str) -> str:
    """The company's careers site, ``https://<slug>.factorialhr.com/``: it redirects to the home-country domain."""
    slug = str(board_identifier or "").strip().lower()
    return f"https://{slug}.factorialhr.com/" if _SLUG_RE.fullmatch(slug) else ""


# Every Factorial company page loads this script bundle, whether or not it lists postings.
_COMPANY_PAGE_MARKER = "/ats/packs/js/CompanyPages/"


def _careers_site_postings(url: str, fetch_text, timeout: int) -> list[AtsPosting] | None:
    """The careers site's postings when it answered with a company page, else ``None`` (try the legacy board).

    A company page that lists nothing is a board with no open postings (issue #201): the legacy endpoints are not
    asked then, since they answer 404 for current boards. Nor are they for a slug with no careers site (HTTP 404 or
    410, raised): a guessed slug cost three requests that way, and in a balanced run 19 guesses spent 57 Factorial
    requests and got the vendor rate-limited (HTTP 429 from the legacy host) and blocked for the rest of the run."""
    try:
        html = fetch_text(url, timeout=timeout)
    except UNCHECKED_ERRORS:
        raise
    except Exception as exc:
        if isinstance(exc, HttpError) and exc.status_code in (404, 410):
            raise
        logger.debug("factorial careers site fetch failed url=%s err=%s", url, exc)
        return None
    postings = parse_careers_site(html)
    return postings if postings or _COMPANY_PAGE_MARKER in (html or "") else None


def parse_careers_site(html: str) -> list[AtsPosting]:
    """Postings of a careers site: each ``job-offer-item`` names its posting URL, place and remote flag."""
    if not html or "job-offer-item" not in html:
        return []
    domains = VENDOR_DATA_BY_NAME["factorial"].domains
    out: list[AtsPosting] = []
    for item in BeautifulSoup(html, "html.parser").select("li.job-offer-item[data-job-postings-url]"):
        apply_url = str(item.get("data-job-postings-url") or "").strip()
        parsed = urlparse(apply_url)
        if parsed.scheme != "https" or not any(domain_matches(parsed.hostname or "", d) for d in domains):
            continue  # stay on Factorial's own hosts
        title_el = item.select_one("span div") or item
        title = " ".join(title_el.get_text(" ", strip=True).split())
        if not title:
            continue
        place = str(item.get("data-location-key") or "").partition(":")[2].replace("-", " ").title()
        remote = str(item.get("data-is-remote") or "").lower() == "true"
        location = ", ".join(part for part in (place, "Remote" if remote else "") if part)
        out.append(AtsPosting(title=title, apply_url=apply_url, location=location))
    return out
