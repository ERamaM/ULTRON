"""Workday CXS JSON and embedded HTML job-board client."""

from __future__ import annotations

import logging
import string
from collections import deque
from collections.abc import Callable
from urllib.parse import urlparse

from ultron.core.ats.clients.base import (
    UNCHECKED_ERRORS,
    AtsClientError,
    AtsHTTPClient,
    AtsPosting,
    BoardPagination,
    locator_has_host,
    locator_url,
    refuse_browser_fallback,
)
from ultron.core.json_walk import iter_json_dicts, load_json_or_none
from ultron.core.rules.term_matching import normalize_text
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded
from ultron.infra.net import URLRejected

logger = logging.getLogger(__name__)

# Pages in a row without one title of the profile's role family after which a board's listing stops: catalog boards
# of large employers (1,000+ postings in chemistry or pharma) spent most of a finance run's Workday requests, drew
# HTTP 429 and paused the vendor for the posting fetch that followed (live finance runs of 2026-12-10).
WORKDAY_DRY_PAGES = 5

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _extract_next_data_script(html: str) -> str | None:
    low = html.translate(_ASCII_LOWER)
    pos = 0
    while True:
        open_start = low.find("<script", pos)
        if open_start == -1:
            return None
        after_name = open_start + 7
        if after_name >= len(low) or not low[after_name].isspace():
            pos = after_name
            continue
        tag_end = low.find(">", after_name)
        if tag_end == -1:
            return None
        open_tag = low[after_name:tag_end]
        pos = tag_end + 1
        if 'id="__next_data__"' not in open_tag and "id='__next_data__'" not in open_tag:
            continue
        close_start = low.find("</script", pos)
        if close_start == -1:
            return None
        return html[pos:close_start]


def _split_locator(locator: str) -> tuple[str, str]:
    clean = str(locator or "").strip()
    if not clean:
        return "", ""
    if clean.startswith(("http://", "https://")):
        parsed = urlparse(clean)
        return parsed.netloc.strip(), parsed.path.strip("/")
    clean = clean.strip("/")
    if "/" not in clean:
        return clean, ""
    host, path = clean.split("/", 1)
    return host, path.strip("/")


def _workday_apply_url(host: str, path: str, external_path: str) -> str:
    clean = str(external_path or "").strip()
    if not clean or not clean.startswith("/"):
        return clean
    clean_path = path.strip("/")
    if not clean_path:
        return locator_url(host, clean)
    site = clean_path.split("/")[-1]
    trimmed = clean.lstrip("/")
    if trimmed in {clean_path, site} or trimmed.startswith((f"{clean_path}/", f"{site}/")):
        return locator_url(host, clean)
    return locator_url(host, clean_path, clean)


def _extract_from_next_data(html: str, host: str, path: str = "") -> list[AtsPosting]:
    raw_json = _extract_next_data_script(html)
    if raw_json is None:
        return []
    payload = load_json_or_none(raw_json)
    if payload is None:
        return []

    out: list[AtsPosting] = []
    for item in iter_json_dicts(payload):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        raw_path = str(item.get("externalPath") or "").strip().replace("\\/", "/")
        apply_url = _workday_apply_url(host, path, raw_path)
        location = str(item.get("locationsText") or "").strip()
        if title and apply_url:
            out.append(AtsPosting(title=title, apply_url=apply_url, location=location))
    deduped: list[AtsPosting] = []
    seen: set[str] = set()
    for posting in out:
        if posting.apply_url in seen:
            continue
        seen.add(posting.apply_url)
        deduped.append(posting)
    return deduped


def _country_facets(payload: dict, preferred_locations: tuple[str, ...]) -> dict[str, list[str]]:
    preferred = {normalize_text(location.strip()) for location in preferred_locations}
    groups = [group for group in payload.get("facets") or [] if isinstance(group, dict)]
    groups.extend(
        child for group in tuple(groups) if group.get("facetParameter") == "locationMainGroup"
        for child in group.get("values") or [] if isinstance(child, dict)
    )
    for group in groups:
        if group.get("facetParameter") == "locationCountry":
            ids = [
                row["id"] for row in group.get("values") or []
                if isinstance(row, dict) and row.get("id") and normalize_text(row.get("descriptor") or "") in preferred
            ]
            return {"locationCountry": ids} if ids else {}
    return {}


def fetch_workday_jobs(
    board_identifier: str,
    timeout: int = 20,
    *,
    client: AtsHTTPClient,
    max_pages: int | None = None,
    preferred_locations: tuple[str, ...] = (),
    in_family: Callable[[str], bool] | None = None,
    pagination: BoardPagination | None = None,
) -> list[AtsPosting]:
    """Fetch open postings from a Workday hosted career site.

    With ``in_family`` (a title test for the profile's role family), each listing (the whole board, and the board
    filtered to the preferred countries) stops after ``WORKDAY_DRY_PAGES`` pages in a row with no title it accepts.
    """
    fetch_json = client.request_json
    fetch_text = client.request_text
    if not locator_has_host(board_identifier):
        raise AtsClientError(f"workday_locator_invalid={board_identifier}")
    host, path = _split_locator(board_identifier)
    if not host:
        raise AtsClientError(f"workday_locator_missing={board_identifier}")
    base_url = locator_url(host, path)
    tenant_path = f"/{path}".partition("/recruiting/")[2]
    tenant = tenant_path.split("/", 1)[0] or host.split(".")[0]
    api_path = f"wday/cxs/{tenant}/{path.split('/')[-1] if path else 'External'}"
    api_url = locator_url(host, api_path, "jobs")
    _WD_PAGE_LIMIT = 20
    _WD_MAX_PAGES = 100  # Safety cap: max 2000 jobs per board
    page_cap = _WD_MAX_PAGES if max_pages is None else max(1, min(_WD_MAX_PAGES, int(max_pages)))
    out: list[AtsPosting] = []
    seen: set[str] = set()
    pages: deque[tuple[dict[str, list[str]], int, int | None]] = deque([({}, 0, None)])
    dry_pages: dict[str, int] = {}  # per listing (its facets): pages in a row without a role-family title
    initial_cxs_error: HttpError | None = None
    for page in range(page_cap):
        if not pages:
            break
        facets, offset, total = pages.popleft()
        if pagination:
            remaining = None if total is None else (total - offset + _WD_PAGE_LIMIT - 1) // _WD_PAGE_LIMIT
            if pagination.before_next_page(out, remaining):
                return out
        try:
            payload = fetch_json(
                api_url,
                method="POST",
                timeout=timeout,
                json_body={"appliedFacets": facets, "limit": _WD_PAGE_LIMIT, "offset": offset, "searchText": ""},
            )
        except RequestBudgetExceeded as exc:
            if out and pagination and pagination.interrupted(exc):
                return out
            if exc.scope in {"host", "vendor"} and out:
                logger.warning(
                    "workday pagination stopped on %s budget board=%s page=%d; returning partial results (%d postings)",
                    exc.scope,
                    board_identifier,
                    page,
                    len(out),
                )
                return out
            raise
        except HostBlocked:
            # The host or the whole vendor is blocked for this run: keep what was collected, no HTML fallback.
            if out:
                return out
            raise
        except HttpError as exc:
            if page == 0:
                initial_cxs_error = exc
                break
            if facets and exc.status_code in {400, 404, 422}:
                logger.debug("workday country filter rejected board=%s status=%s", board_identifier, exc.status_code)
                continue
            logger.warning(
                "workday pagination aborted board=%s page=%d offset=%d error=%s; returning partial results (%d postings)",
                board_identifier,
                page,
                offset,
                exc,
                len(out),
            )
            break
        except URLRejected:
            raise
        except Exception as exc:
            logger.warning(
                "workday pagination aborted board=%s page=%d offset=%d error=%s; returning partial results (%d postings)",
                board_identifier,
                page,
                offset,
                exc,
                len(out),
            )
            break
        jobs = payload.get("jobPostings", []) if isinstance(payload, dict) else []
        if not jobs:
            continue
        # Workday can report total=0 on later pages even when there are more jobs.
        if offset == 0 and isinstance(payload.get("total"), int) and payload["total"] > 0:
            total = payload["total"]
        next_offset = offset + _WD_PAGE_LIMIT
        if len(jobs) >= _WD_PAGE_LIMIT and (total is None or next_offset < total):
            if page == 0 and preferred_locations:
                country_facets = _country_facets(payload, preferred_locations)
                if country_facets:
                    pages.append((country_facets, 0, None))
            if not _listing_ran_dry(jobs, facets, dry_pages, in_family):
                pages.append((facets, next_offset, total))
        for job in jobs:
            if not isinstance(job, dict):
                continue
            title = str(job.get("title") or "").strip()
            apply_url = _workday_apply_url(host, path, str(job.get("externalPath") or ""))
            location = str(job.get("locationsText") or "").strip()
            posted_at = str(job.get("postedOn") or "").strip() or None
            if title and apply_url and apply_url not in seen:
                seen.add(apply_url)
                out.append(
                    AtsPosting(
                        title=title, apply_url=apply_url, location=location, posted_at=posted_at, raw_payload=job
                    )
                )
    else:
        if pages and max_pages is None:
            logger.warning(
                "workday pagination truncated at safety cap board=%s pages=%d postings=%d",
                board_identifier,
                page_cap,
                len(out),
            )
    if out:
        return out

    html = ""
    try:
        html = fetch_text(base_url, timeout=timeout)
    except UNCHECKED_ERRORS:
        raise
    except Exception:
        if initial_cxs_error is not None:
            raise initial_cxs_error
        refuse_browser_fallback()
    out = _extract_from_next_data(html, host, path)
    if not out and initial_cxs_error is not None:
        raise initial_cxs_error
    # No postings extracted: an empty board, not an error.
    return out


def _listing_ran_dry(
    jobs: list, facets: dict[str, list[str]], dry_pages: dict[str, int], in_family: Callable[[str], bool] | None,
) -> bool:
    """Whether the listing of ``facets`` has now gone ``WORKDAY_DRY_PAGES`` pages without a role-family title."""
    if in_family is None:
        return False
    key = repr(sorted(facets.items()))
    if any(isinstance(job, dict) and in_family(str(job.get("title") or "")) for job in jobs):
        dry_pages[key] = 0
        return False
    dry_pages[key] = dry_pages.get(key, 0) + 1
    return dry_pages[key] >= WORKDAY_DRY_PAGES


_JOB_SEGMENT = "job"
_REQUISITION_SUFFIX_CHARS = frozenset(string.ascii_uppercase + string.digits + "-")


def posting_hints_from_url(url: str) -> tuple[str, str]:
    """The title and place a Workday posting URL spells: ``/job/Madrid/Senior-Accountant--Reporting_R0040054`` gives
    ``("Senior Accountant - Reporting", "Madrid")``. A URL with no place segment (``/job/Process-Engineer_R0027731``)
    gives the title only, and only when its slug ends in a requisition; ``("", "")`` for any other URL.

    Campaign E16: with the Workday API blocked, Madrid accountant postings at Rovi, Weir and Pluxee kept their
    page title ("Careers - rovi.wd3.myworkdayjobs.com") and were discarded as another role family.
    """
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if not host.endswith((".myworkdayjobs.com", ".myworkdaysite.com")):
        return "", ""
    parts = [part for part in parsed.path.split("/") if part]
    if _JOB_SEGMENT not in parts:
        return "", ""
    after = parts[parts.index(_JOB_SEGMENT) + 1:]
    if not after:
        return "", ""
    place, slug = ("", after[0]) if len(after) == 1 else (after[0], after[1])
    name, sep, requisition = slug.rpartition("_")
    has_requisition = bool(sep and requisition and set(requisition.upper()) <= _REQUISITION_SUFFIX_CHARS)
    if not has_requisition:
        if not place:
            return "", ""  # a lone segment without a requisition is no posting slug
        name = slug
    return _spell(name), _spell(place)


def _spell(segment: str) -> str:
    # Workday writes a space as "-" and a separator (" - ", ", ") as a run of two or three.
    words = (" ".join(chunk.replace("-", " ").split()) for chunk in segment.replace("---", "--").split("--"))
    return " - ".join(word for word in words if word)
