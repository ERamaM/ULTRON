"""``fetch``: download candidate pages and extract postings."""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from ultron.core.ats.board_policy import vendor_domains
from ultron.core.ats.clients import AtsClientError
from ultron.core.ats.clients.bamboohr import bamboohr_workplace
from ultron.core.ats.clients.occupop import (
    occupop_detail_url,
    occupop_job_from_detail,
    occupop_job_ref,
    occupop_posting_url,
)
from ultron.core.ats.clients.successfactors import SuccessFactorsPages
from ultron.core.ats.clients.workable import workable_locations
from ultron.core.ats.clients.workday import posting_hints_from_url
from ultron.core.ats.registry import board_company_hint
from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR
from ultron.core.decision.unit import load_allowed_domains
from ultron.core.discovery.blocked_sources import is_blocked_host, is_blocked_source
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.discovery.employer_links import EMPLOYER_INDEX
from ultron.core.discovery.localized_queries import explicit_local_titles
from ultron.core.discovery.url_filter import canonicalize_url_for_allowlist, domain_of, is_domain_allowed, normalize_url
from ultron.core.extractors import parse_ats_page
from ultron.core.extractors.base import (
    ats_canonical_domain,
    detect_ats_fingerprint,
    parse_generic,
    recover_structured_body,
)
from ultron.core.extractors.phenom import is_removed, job_detail, phenom_job
from ultron.core.extractors.text import (
    CHALLENGE_TEXT_LIMIT,
    SHELL_TEXT_LIMIT,
    html_to_text,
    is_challenge_text,
    script_placeholder,
    strict_challenge_html,
)
from ultron.core.feeds.urls import is_aggregator_host
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl, ExtractedJob, JobRawPage
from ultron.core.rules.hard_filters import is_open_status_ok
from ultron.core.text_clean import clean_text
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded, SourceChallenge, VendorBlocked
from ultron.infra.net import HttpClient, URLRejected, top_hosts
from ultron.infra.robots import RobotsCache
from ultron.infra.urlpolicy import admit_url
from ultron.seeds.inventory import successfactors_inventory_hosts
from ultron.stages import fetch_progress, http_factory, title_options
from ultron.stages.board_listing import (
    BOARD_LISTING_FIELDS,
    MIN_BOARD_TEXT_CHARS,
    board_listing_job,
    listed_job,
    reads_job_api,
    recover_listing_body,
)
from ultron.stages.feed_listing import feed_listing_job
from ultron.stages.fetch_order import fetch_order
from ultron.stages.http_factory import client_for_run
from ultron.storage import runs

_GH_JOB_RE = re.compile(r"^/([^/]+)/(?:embed/)?jobs/([0-9]+)(?:/|$)", re.IGNORECASE)
_WORKABLE_BOARD_JOB_RE = re.compile(r"^/([^/]+)/j/([A-Za-z0-9]{6,})(?:/|$)")
_WORKABLE_SHORT_JOB_RE = re.compile(r"^/j/([A-Za-z0-9]{6,})(?:/|$)")
_SPA_BODY_MIN_CHARS = 400
# Consecutive 403/429 responses from one host before HttpClient stops sending it requests. Every response
# counts (HttpClient's retries of a 429 included) and any other status resets the streak, so a rate-limiting
# host trips the breaker after one URL's attempts. Retries, redirect hops and fallback calls are covered too.
HOST_BLOCK_THRESHOLD = http_factory.HOST_BLOCK_THRESHOLD
# Global stop: once at least this many URLs failed to load at all (DNS failures, connection errors, timeouts)
# and they are at least half of the URLs attempted, the network or proxy is assumed down and the rest is skipped.
# Pages of a vendor that is only paused (not blocked) are retried once after the other pages; fetch waits at most this
# many seconds in all for the pause to end first (campaign C16 lost a valid employer's Workable pages to a pause).
# Pauses double through the run, so the one fetch meets may be a later, longer one: A/B session rn1 met Workday's
# fourth (480 s) and lost 107 postings after a 150 s wait. The wait sends no request; a pause that outlasts what is
# left of it is not waited at all, and its pages are skipped as ``vendor_blocked``.
MAX_PAUSE_WAIT = 600.0
NAV_FAILURE_STOP_THRESHOLD = 50
NAV_FAILURE_STOP_RATIO = 0.5


def should_stop_on_nav_failures(nav_failures: int, attempted: int) -> bool:
    """Return True when fetch failure rate exceeds the circuit-breaker threshold."""
    return nav_failures >= NAV_FAILURE_STOP_THRESHOLD and nav_failures >= NAV_FAILURE_STOP_RATIO * max(attempted, 1)


def _host_is(host: str, domain: str) -> bool:
    """True when ``host`` is ``domain`` or one of its subdomains (label-aware, not a substring test)."""
    host = host.lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


def _greenhouse_api_fallback(
    candidate: CandidateUrl, client, *, stop_on_block: bool = False,
) -> tuple[ExtractedJob, str] | None:
    parsed = urlsplit(candidate.normalized_url)
    host = (parsed.hostname or "").lower()
    board, job_id = "", ""
    if host == "greenhouse.io" or host.endswith(".greenhouse.io"):
        match = _GH_JOB_RE.match(parsed.path or "")
        if match:
            board, job_id = match.group(1), match.group(2)
    if (not board or not job_id) and str(candidate.source_key or "").lower().startswith("greenhouse:"):
        board = candidate.source_key.split(":", 1)[1].strip()
        gh_jids = parse_qs(parsed.query).get("gh_jid") or parse_qs(urlsplit(candidate.source_url).query).get("gh_jid")
        if gh_jids and gh_jids[0].isdigit():
            job_id = gh_jids[0]
    if not board or not job_id:
        return None
    # One API host serves every board, EU ones included: boards-api.eu.greenhouse.io does not resolve, so an EU
    # posting's API read failed and fetch paid its page and redirect instead.
    api_url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
    try:
        payload = client.request_json(api_url, allowed_domains=("greenhouse.io",))
    except HttpError as exc:
        if stop_on_block and (isinstance(exc, HostBlocked) or exc.status_code in (403, 429)):
            raise
        return None
    except (RequestBudgetExceeded, URLRejected, ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or not payload.get("title"):
        return None
    loc_obj = payload.get("location")
    job = listed_job(
        candidate, title=str(payload.get("title") or ""),
        company=str(payload.get("company_name") or candidate.ats_company or board),
        location=str(loc_obj.get("name") or "") if isinstance(loc_obj, dict) else "",
        body_text=html_to_text(str(payload.get("content") or "")),
        apply_url=str(payload.get("absolute_url") or ""),
        published=str(payload.get("first_published") or ""), updated_at=str(payload.get("updated_at") or ""),
    )
    return job, job.apply_url


def _job_api_posting(candidate: CandidateUrl, client, allowed_domains: list[str]) -> PostingFetch | None:
    """A Greenhouse board posting read from the per-job API, or ``None`` to read its page instead."""
    try:
        strict = getattr(client, "strict_source_quarantine", False) is True
        fallback = _greenhouse_api_fallback(candidate, client, stop_on_block=strict)
    except VendorBlocked:
        raise
    except SourceChallenge:
        return _challenge_fetch_error(candidate.normalized_url)
    except HostBlocked:
        return PostingFetch(error={"url": candidate.normalized_url, "error": "host_blocked"}, sent=False)
    except HttpError as exc:
        return PostingFetch(error={"url": candidate.normalized_url, "error": "inaccessible", "status": exc.status_code})
    if fallback is None or len((fallback[0].body_text or "").strip()) < MIN_BOARD_TEXT_CHARS:
        return None
    job = fallback[0]
    job.apply_url = resolve_apply_url(candidate, job.apply_url, None, allowed_domains)
    job.domain = domain_of(job.apply_url)
    job.apply_available = True  # listed on the board right now, like a listing with text
    return PostingFetch(job=job, ats_fingerprint=True, final_url=job.apply_url)


def _misses_board_title(candidate: CandidateUrl, low_body: str) -> bool:
    """Whether a Greenhouse board listing's title is absent from the fetched page text (case and spacing ignored)."""
    if candidate.source_type != "ats_api" or not str(candidate.source_key or "").lower().startswith("greenhouse:"):
        return False
    title = " ".join(clean_text(candidate.ats_title).casefold().split())
    return bool(title) and title not in " ".join(low_body.split())


def _greenhouse_api_enrich(candidate: CandidateUrl, job: ExtractedJob, client) -> tuple[ExtractedJob, bool]:
    body = (job.body_text or "").strip()
    low_body = body.lower()
    is_gh_host = job.domain == "greenhouse.io" or job.domain.endswith(".greenhouse.io")
    looks_like_form_shell = (
        is_gh_host
        and len(body) < 1600
        and "apply for this job" in low_body
        and ("first name *" in low_body or "indicates a required field" in low_body)
    )
    # A page that never names the board's posting title is a site shell (Toloka's menu, campaign C21), not the
    # posting, however long: the API's description replaces it.
    shell = looks_like_form_shell or _misses_board_title(candidate, low_body)
    if not shell and (len(body) >= _SPA_BODY_MIN_CHARS or (is_gh_host and len(body) >= 80)):
        return job, False
    fallback = _greenhouse_api_fallback(candidate, client)
    if fallback is None:
        return job, False
    api_job, _ = fallback
    api_body = (api_job.body_text or "").strip()
    if not api_body or (not shell and len(api_body) <= len(body)):
        return job, False
    return job.model_copy(update={
        "title": api_job.title or job.title,
        "location": api_job.location or job.location,
        "remote_text": api_job.remote_text or job.remote_text,
        "body_text": api_job.body_text,
        "posting_date": api_job.posting_date or job.posting_date,
        "posting_date_verified": api_job.posting_date_verified or job.posting_date_verified,
        "updated_at": api_job.updated_at or job.updated_at,
    }), True


def _workable_api_enrich(candidate: CandidateUrl, job: ExtractedJob, client) -> ExtractedJob:
    if len((job.body_text or "").strip()) >= _SPA_BODY_MIN_CHARS:
        return job
    parsed = urlsplit(candidate.normalized_url)
    host = (parsed.hostname or "").lower()
    if not (host == "workable.com" or host.endswith(".workable.com")):
        return job
    board = ""
    shortcode = ""
    m = _WORKABLE_BOARD_JOB_RE.match(parsed.path or "")
    if m:
        board, shortcode = m.group(1), m.group(2)
    else:
        sm = _WORKABLE_SHORT_JOB_RE.match(parsed.path or "")
        if sm and str(candidate.source_key or "").lower().startswith("workable:"):
            board = candidate.source_key.split(":", 1)[1].strip()
            shortcode = sm.group(1)
    if not board or not shortcode:
        return job
    api_url = f"https://apply.workable.com/api/v2/accounts/{board}/jobs/{shortcode}"
    try:
        payload = client.request_json(api_url, allowed_domains=("workable.com",))
    except (RequestBudgetExceeded, HttpError, URLRejected, ValueError, TypeError):
        return job
    if not isinstance(payload, dict):
        return job
    sections = [
        html_to_text(str(payload.get(k) or ""))
        for k in ("description", "requirements", "benefits")
    ]
    body_text = "\n\n".join(s for s in sections if s)
    if not body_text:
        return job
    location = "; ".join(workable_locations(payload))
    workplace = str(payload.get("workplace") or "").strip().lower()
    remote_text = job.remote_text
    if workplace == "hybrid":
        remote_text = "Hybrid"
    elif payload.get("remote") is True or workplace == "remote":
        remote_text = f"Remote {location}".strip()
    return job.model_copy(update={
        "title": clean_text(payload.get("title") or job.title),
        "location": clean_text(location or job.location),
        "remote_text": clean_text(remote_text),
        "body_text": body_text,
        "posting_date": str(payload.get("published") or job.posting_date or "").strip() or None,
        "posting_date_verified": bool(payload.get("published")) or job.posting_date_verified,
    })


def _workable_closed_redirect(url: str, final_url: str) -> bool:
    original = urlsplit(url)
    final = urlsplit(final_url)
    return (
        original.hostname == final.hostname == "apply.workable.com"
        and bool(_WORKABLE_BOARD_JOB_RE.match(original.path) or _WORKABLE_SHORT_JOB_RE.match(original.path))
        and parse_qs(final.query).get("not_found") == ["true"]
    )


def is_closed_redirect(url: str, final_url: str) -> bool:
    """Whether a posting request was redirected to the vendor's closed-posting page (Workable, Greenhouse)."""
    return _workable_closed_redirect(url, final_url) or _greenhouse_closed_redirect(url, final_url)


def _greenhouse_closed_redirect(url: str, final_url: str) -> bool:
    """A Greenhouse job URL that redirected to its board with ``?error=true`` (closed or removed job)."""
    original = urlsplit(url)
    final = urlsplit(final_url)
    return (
        _host_is(original.hostname or "", "greenhouse.io")
        and _host_is(final.hostname or "", "greenhouse.io")
        and bool(_GH_JOB_RE.match(original.path))
        and parse_qs(final.query).get("error") == ["true"]
    )


_BAMBOO_JOB_RE = re.compile(r"^/careers/([0-9]+)(?:/|$)", re.IGNORECASE)
_WD_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")


def _workday_cxs_detail_url(url: str) -> str | None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if not host.endswith((".myworkdayjobs.com", ".myworkdaysite.com")):
        return None
    segments = [seg for seg in (parsed.path or "").split("/") if seg]
    if "job" not in segments:
        return None
    job_idx = segments.index("job")
    prefix = segments[:job_idx]
    if prefix and _WD_LOCALE_RE.match(prefix[0]):
        prefix = prefix[1:]
    if not prefix:
        return None
    site = prefix[-1]
    # A shared host (``wd5.myworkdaysite.com/recruiting/<tenant>/<site>``) names the tenant in the path, as the
    # board client reads it; the host label ("wd5") is not a tenant and the API answers 422.
    tenant = prefix[prefix.index("recruiting") + 1] if "recruiting" in prefix[:-2] else host.split(".")[0]
    rest = "/".join(segments[job_idx:])
    return f"https://{host}/wday/cxs/{tenant}/{site}/{rest}"


def _workday_publication(info: dict, job: ExtractedJob) -> tuple[str | None, bool]:
    if job.posting_date and job.posting_date_verified:
        return job.posting_date, True
    posted = str(info.get("postedOn") or "").strip()
    start = str(info.get("startDate") or "").strip()
    for value in (posted, start):
        if value:
            try:
                datetime.fromisoformat(value)
            except ValueError:
                continue
            return value, True
    return job.posting_date or posted or start or None, False


def _workday_api_enrich(candidate: CandidateUrl, job: ExtractedJob, client) -> tuple[ExtractedJob, bool]:
    body = (job.body_text or "").strip()
    if len(body) >= _SPA_BODY_MIN_CHARS:
        return job, False
    cxs_url = _workday_cxs_detail_url(candidate.normalized_url) or _workday_cxs_detail_url(job.apply_url)
    if not cxs_url:
        return job, False
    try:
        payload = client.request_json(cxs_url, allowed_domains=("myworkdayjobs.com", "myworkdaysite.com"))
    except (RequestBudgetExceeded, HttpError, URLRejected, ValueError, TypeError):
        return job, False
    info = payload.get("jobPostingInfo") if isinstance(payload, dict) else None
    if not isinstance(info, dict):
        return job, False
    desc = html_to_text(str(info.get("jobDescription") or ""))
    if len(desc) <= len(body):
        return job, False
    remote_type = str(info.get("remoteType") or "").strip()
    location = str(info.get("location") or candidate.ats_location or job.location).strip()
    company = candidate.ats_company or job.company
    posting_date, verified = _workday_publication(info, job)
    enriched = job.model_copy(update={
        "title": clean_text(info.get("title") or candidate.ats_title or job.title),
        "company": clean_text(company),
        "location": clean_text(location),
        "remote_text": clean_text(f"{remote_type} {location}".strip() if remote_type else job.remote_text),
        "body_text": desc,
        "posting_date": posting_date,
        "posting_date_verified": verified,
    })
    # Only a title and body supplied together by this posting's API corroborate a board hint.
    if isinstance(info.get("title"), str) and info["title"].strip() and isinstance(info.get("jobDescription"), str):
        enriched._field_provenance = {**job._field_provenance, "posting_detail": "workday_cxs"}
    return enriched, True


def _bamboohr_api_enrich(candidate: CandidateUrl, job: ExtractedJob, client) -> tuple[ExtractedJob, bool]:
    body = (job.body_text or "").strip()
    if len(body) >= _SPA_BODY_MIN_CHARS:
        return job, False
    for raw_url in (candidate.normalized_url, job.apply_url):
        parsed = urlsplit(raw_url)
        host = (parsed.hostname or "").lower()
        if not (host == "bamboohr.com" or host.endswith(".bamboohr.com")):
            continue
        match = _BAMBOO_JOB_RE.match(parsed.path or "")
        if not match:
            continue
        detail_url = f"https://{host}/careers/{match.group(1)}/detail"
        try:
            payload = client.request_json(detail_url, allowed_domains=("bamboohr.com",))
        except (RequestBudgetExceeded, HttpError, URLRejected, ValueError, TypeError):
            return job, False
        result = payload.get("result") if isinstance(payload, dict) else None
        opening = result.get("jobOpening") if isinstance(result, dict) else None
        if not isinstance(opening, dict):
            return job, False
        desc = html_to_text(str(opening.get("description") or ""))
        if len(desc) <= len(body):
            return job, False
        loc_obj = opening.get("location") if isinstance(opening.get("location"), dict) else {}
        loc_str = ", ".join(
            str(loc_obj.get(k) or "").strip()
            for k in ("city", "state", "addressCountry")
            if loc_obj.get(k)
        ).strip(", ")
        # The vendor's workplace type is authoritative: prose such as "some remote workers" must not make
        # an on-site posting look remote.
        remote_parts = (bamboohr_workplace(opening), job.remote_text or loc_str)
        remote_text = " | ".join(dict.fromkeys(clean_text(part) for part in remote_parts if clean_text(part)))
        return job.model_copy(update={
            "title": clean_text(opening.get("jobOpeningName") or candidate.ats_title or job.title),
            "location": clean_text(loc_str or candidate.ats_location or job.location),
            "remote_text": remote_text,
            "body_text": desc,
            "posting_date": str(opening.get("datePosted") or job.posting_date or "").strip() or None,
            "posting_date_verified": bool(opening.get("datePosted")) or job.posting_date_verified,
        }), True
    return job, False


def successfactors_posting_host(client, url: str) -> str:
    """Return the registered exact SAP host of a URL, if a client recognises it."""
    try:
        host = (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""
    return host if isinstance(client, HttpClient) and client.requires_scoped_host(host) else ""


def get_posting_page(client, url: str) -> tuple[int, str, str]:
    """``(status, final_url, body)`` of a posting. An Occupop posting link answers a redirect to a script-only page
    on another host, so its body is the vendor's job JSON instead (requested on the vendor's domain only).
    A registered SAP host uses its exact-host sitemap policy even without candidate provenance."""
    if host := successfactors_posting_host(client, url):
        try:
            final_url, html = SuccessFactorsPages().request(host, normalize_url(url), client)
        except AtsClientError as exc:
            raise HttpError(str(exc)) from exc
        return 200, final_url, html
    if ref := occupop_job_ref(url):
        return client.get_text(occupop_detail_url(ref), allowed_domains=vendor_domains("occupop"))
    return client.get_text(url)


def occupop_posting_job(url: str, body: str, *, company_hint: str = "") -> tuple[ExtractedJob | None, str]:
    """``(job, "")`` from the Occupop job JSON fetched by :func:`get_posting_page`, or ``(None, reason)``."""
    try:
        payload = json.loads(body or "")
    except ValueError:
        return None, "extract_failed: invalid Occupop job JSON"
    job = occupop_job_from_detail(payload, occupop_posting_url(occupop_job_ref(url)), company_hint=company_hint)
    if job is None:  # {"job": null}, or a job marked closed or inactive
        return None, "expired_or_closed"
    return job, ""


def page_canonical_url(html: str, base_url: str) -> str | None:
    """The page's ``<link rel="canonical">`` resolved against ``base_url``; ``None`` unless it is an http(s) URL."""
    if not html or "canonical" not in html.lower():
        return None
    link = BeautifulSoup(html, "html.parser").find("link", attrs={"rel": "canonical"}, href=True)
    href = str(link.get("href") or "").strip() if link is not None else ""
    if not href:
        return None
    try:
        return admit_url(urljoin(base_url, href)).url  # http(s) only, no credentials, no private IP literal
    except (URLRejected, ValueError):
        return None


def _allowlist_url(raw_url: str, candidate: CandidateUrl, allowed_domains: list[str]) -> str:
    """``raw_url`` normalized; a custom-domain ``?gh_jid=`` URL of a known Greenhouse board becomes its board URL."""
    source_key = str(candidate.source_key or "")
    board_label = f"[{source_key}]" if source_key.lower().startswith("greenhouse:") else ""
    return canonicalize_url_for_allowlist(raw_url, board_label, allowed_domains)


def resolve_apply_url(
    candidate: CandidateUrl, final_url: str, canonical_url: str | None, allowed_domains: list[str]
) -> str:
    """First of final URL, rel=canonical and candidate URL that lies on the ATS allowlist; else the final URL.

    A final URL on a blocked or aggregator host is kept as is, so the filter still discards it.

    The canonical link is page-controlled, so it only counts when it names a vendor job (not a board root, which
    would merge every posting of the board into one identity).
    """
    final_host = domain_of(normalize_url(final_url))
    if is_aggregator_host(final_host) or is_blocked_host(final_host):
        return normalize_url(final_url)  # stays discardable by the filter, whatever the page links to
    for raw_url, page_controlled in ((final_url, False), (canonical_url, True), (candidate.normalized_url, False)):
        if not raw_url:
            continue
        url = _allowlist_url(raw_url, candidate, allowed_domains)
        if not is_domain_allowed(domain_of(url), allowed_domains):
            continue
        if page_controlled and canonical_job_identity(url).identity_key.startswith(("url:", "raw:")):
            continue
        return url
    return _allowlist_url(final_url, candidate, allowed_domains)


def has_ats_fingerprint(html: str) -> bool:
    """MARK III ``verification_fetch`` condition: a vendor fingerprint with a known canonical domain."""
    vendor = detect_ats_fingerprint(html or "")
    return bool(vendor and ats_canonical_domain(vendor))


_SCRIPT_TAG_RE = re.compile(r"<script\b", re.IGNORECASE)


def unusable_page_reason(html: str, job: ExtractedJob) -> str | None:
    """``blocked`` for a short bot-challenge page, ``js_shell`` for a script-rendered page with almost no text."""
    body = (job.body_text or "").strip()
    if len(body) >= CHALLENGE_TEXT_LIMIT:
        return None
    visible = html_to_text(html)
    if is_challenge_text(visible):
        return "blocked"
    shell = len(visible) < SHELL_TEXT_LIMIT and len(body) < SHELL_TEXT_LIMIT
    if shell and _SCRIPT_TAG_RE.search(html):
        if job.valid_through_expired:
            return "expired_or_closed"
        # A vendor embed can still provide hints. A bare metadata page without a usable description
        # must not look open just because a URL in its own script names an ATS.
        empty_posting = (
            (not body or script_placeholder(body)) and "application/ld+json" in html and "jobposting" in html.lower()
        )
        if empty_posting or not has_ats_fingerprint(html):
            return "js_shell"
    return None


@dataclass
class PostingFetch:
    """The outcome of fetching one posting: its job, or the error record ``fetch`` writes for it.

    ``sent`` is false when no request reached the posting host (a blocked host), and ``navigation_failure`` is
    true when the network itself failed (no HTTP response, or no name resolution).
    """

    job: ExtractedJob | None = None
    error: dict | None = None
    ats_fingerprint: bool = False
    sent: bool = True
    navigation_failure: bool = False
    # The URL read after HTTP redirects; a page's own canonical link never changes it.
    final_url: str = ""


def _challenge_fetch_error(url: str) -> PostingFetch:
    return PostingFetch(error={"url": url, "error": "blocked", "status": 200})


FAILED_PREFIXES = ("http_error", "url_rejected", "host_blocked", "inaccessible", "vendor_blocked")


def posting_status(result: PostingFetch) -> str:
    """``open``, ``closed``, ``failed`` (no usable response) or ``unusable`` (nothing that reads as a posting)."""
    if result.job is not None:
        job = result.job
        if not job.title:
            return "unusable"
        open_ok = is_open_status_ok(job.body_text, job.apply_available, job.is_open_hint,
                                    expired=job.valid_through_expired)
        return "open" if open_ok else "closed"
    error = str((result.error or {}).get("error") or "")
    if error == "expired_or_closed":
        return "closed"
    return "failed" if error.startswith(FAILED_PREFIXES) else "unusable"


def _fallback_or(candidate: CandidateUrl, client, error: dict, **flags) -> PostingFetch:
    """The Greenhouse API copy of the posting when policy allows it, else ``error``."""
    denied = error.get("status") in (403, 429) or error.get("error") == "host_blocked"
    if denied and getattr(client, "strict_source_quarantine", False) is True:
        return PostingFetch(error=error, **flags)
    fallback = _greenhouse_api_fallback(candidate, client)
    if fallback is not None:
        return PostingFetch(job=fallback[0], ats_fingerprint=True, **{k: v for k, v in flags.items() if k == "sent"})
    return PostingFetch(error=error, **flags)


def _workable_error_landing(candidate: CandidateUrl, client, status: int) -> PostingFetch:
    # The HTML has no posting evidence, but an exact board and job ID can still resolve on the vendor API.
    url = candidate.normalized_url
    stub = ExtractedJob(apply_url=url, domain=domain_of(url), company=clean_text(candidate.ats_company))
    job = _workable_api_enrich(candidate, stub, client)
    if job.title and job.body_text:
        return PostingFetch(job=job, ats_fingerprint=True, final_url=url)
    return PostingFetch(error={"url": url, "error": "inaccessible: workable error landing", "status": status})


def successfactors_pages_for_inventory() -> SuccessFactorsPages:
    """Apply the sitemap policy even to web and saved URLs on previously stored SAP boards."""
    return SuccessFactorsPages(successfactors_inventory_hosts())


def _fetch_successfactors(candidate: CandidateUrl, board: str, client, pages: SuccessFactorsPages) -> PostingFetch:
    url = candidate.normalized_url
    try:
        final_url, html = pages.request(board, url, client)
    except VendorBlocked:
        raise
    except SourceChallenge:
        return _challenge_fetch_error(url)
    except HostBlocked:
        return PostingFetch(error={"url": url, "error": "host_blocked"}, sent=False)
    except HttpError as exc:
        error = "expired_or_closed" if exc.status_code in {404, 410} else f"http_error: {exc}"
        return PostingFetch(error={"url": url, "error": error, "status": exc.status_code})
    except (AtsClientError, URLRejected) as exc:
        return PostingFetch(error={"url": url, "error": str(exc)})
    page = JobRawPage(url=url, final_url=final_url, status_code=200, html=html)
    try:
        job = parse_generic(page, ats_hints={"company": candidate.ats_company})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return PostingFetch(error={"url": url, "error": f"extract_failed: {exc!r}"})
    job = recover_structured_body(page, job)
    if reason := unusable_page_reason(html, job):
        return PostingFetch(error={"url": url, "error": reason, "status": 200})
    job.apply_url = normalize_url(final_url)
    job.domain = domain_of(job.apply_url)
    return PostingFetch(job=job, ats_fingerprint=True, final_url=job.apply_url)


def fetch_posting(
    candidate: CandidateUrl, client, allowed_domains: list[str], *,
    successfactors_pages: SuccessFactorsPages | None = None, robots: RobotsCache | None = None,
    use_hints: bool = True,
) -> PostingFetch:
    """Fetch and extract one candidate posting, with the vendor API enrichers and fallbacks ``fetch`` uses.

    ``VendorBlocked`` and ``RequestBudgetExceeded`` propagate: the caller decides how its budgets react.
    """
    url = candidate.normalized_url
    if is_blocked_source(url):  # never requested: the site's terms forbid automated access
        return PostingFetch(error={"url": url, "error": "blocked_source"})
    parsed = urlsplit(url)
    vendor, _, board = candidate.source_key.partition(":")
    host = (parsed.hostname or "").rstrip(".")
    known_sap_host = successfactors_pages is not None and host in successfactors_pages.known_hosts
    if (vendor.lower() == SUCCESSFACTORS_VENDOR or candidate.matched_vendor == SUCCESSFACTORS_VENDOR
            or known_sap_host or _host_is(host, "jobs2web.com")):
        if vendor.lower() != SUCCESSFACTORS_VENDOR:
            board = host if known_sap_host else ""
        return _fetch_successfactors(candidate, board, client, successfactors_pages or SuccessFactorsPages())
    if reads_job_api(candidate) and (listed := _job_api_posting(candidate, client, allowed_domains)) is not None:
        return listed
    try:
        if candidate.source_type == EMPLOYER_INDEX or candidate.query_bucket == "extension":
            policy = robots or RobotsCache()
            if not policy.allows(client, url):
                error = {"url": url, "error": "robots_restricted"}
                if policy.unavailable(url):
                    error["policy_unavailable"] = True
                return PostingFetch(error=error, sent=False)
            status, final_url, html = client.get_text(url, follow_redirects=False, retry_rate_limited=False)
        elif _host_is(parsed.hostname or "", "greenhouse.io") and _GH_JOB_RE.match(parsed.path):
            # Try the job API after the first 429, before an HTML retry can trip the vendor breaker.
            status, final_url, html = client.get_text(url, retry_rate_limited=False)
        else:
            status, final_url, html = get_posting_page(client, url)
    except VendorBlocked:
        raise  # a vendor-wide block is the caller's budget decision, not this posting's outcome
    except SourceChallenge:
        return _challenge_fetch_error(url)
    except HostBlocked:
        return _fallback_or(candidate, client, {"url": url, "error": "host_blocked"}, sent=False)
    except HttpError as exc:
        error = {"url": url, "error": f"http_error: {exc}", "status": exc.status_code}
        return _fallback_or(candidate, client, error, navigation_failure=exc.status_code is None)
    except URLRejected as exc:
        # With no network, name resolution fails first.
        return PostingFetch(error={"url": url, "error": f"url_rejected: {exc}"},
                            navigation_failure=str(exc) == "dns_resolution_failed")
    if status >= 300:
        error = {"url": url, "error": "expired_or_closed" if status in {404, 410} else "inaccessible", "status": status}
        if status in {403, 429} or status >= 500:
            return _fallback_or(candidate, client, error)
        return PostingFetch(error=error)
    if is_closed_redirect(url, final_url):
        return PostingFetch(error={"url": url, "error": "expired_or_closed", "status": status})
    final = urlsplit(final_url)
    if final.hostname == "apply.workable.com" and final.path.rstrip("/") == "/oops":
        return _workable_error_landing(candidate, client, status)
    if occupop_job_ref(url):
        job, reason = occupop_posting_job(url, html, company_hint=candidate.ats_company)
        if job is None:
            return PostingFetch(error={"url": url, "error": reason, "status": status})
        return PostingFetch(job=job, ats_fingerprint=True, final_url=normalize_url(final_url))
    if (detail := job_detail(html)) is not None:
        if is_removed(detail):
            return PostingFetch(error={"url": url, "error": "expired_or_closed", "status": status})
        page_url = normalize_url(final_url)
        if job := phenom_job(detail, page_url, company_hint=clean_text(candidate.ats_company)):
            return PostingFetch(job=job, ats_fingerprint=True, final_url=page_url)
    result = _extract_page(candidate, client, allowed_domains, (status, final_url, html), use_hints=use_hints)
    result.final_url = normalize_url(final_url)
    return result


def redirected_to_home_page(url: str, final_url: str) -> bool:
    """Whether a link with a path of its own ended on a site's bare home page (no path, no query)."""
    start, end = urlsplit(url), urlsplit(final_url or url)
    return start.path.strip("/") != "" and end.path.strip("/") == "" and not end.query


PLACEHOLDER_BODY_LIMIT = 300
_PLACEHOLDER_TITLES = frozenset({"careers", "jobs", "workday", "job details"})


def _spell_workday_url(job: ExtractedJob, url: str) -> None:
    """A Workday page the API did not describe keeps a placeholder title ("Careers - acme.wd3.myworkdayjobs.com"):
    the posting URL spells the real title and place (see ``posting_hints_from_url``)."""
    title, place = posting_hints_from_url(url)
    if not title:
        return
    current = (job.title or "").strip().lower()
    if not current or "myworkday" in current or current in _PLACEHOLDER_TITLES:
        job.title = title
    if not (job.location or "").strip() and place:
        job.location = place


def _extract_page(candidate: CandidateUrl, client, allowed_domains: list[str], page_data: tuple, *,
                  use_hints: bool = True) -> PostingFetch:
    """Parse a fetched posting page, enrich it from the vendor API and settle its apply URL."""
    url = candidate.normalized_url
    status, final_url, html = page_data
    page = JobRawPage(url=url, final_url=final_url, status_code=status, html=html,
                      canonical_url=page_canonical_url(html, final_url))
    # Same hint keys and sources as MARK III's verification_fetch.
    ats_hints = {
        "title": candidate.ats_title,
        # A web find on a vendor host ("job-boards.greenhouse.io/offerup/...") has no company hint; the board slug
        # names the company better than the host label ("Job Boards").
        "company": candidate.ats_company or board_company_hint(url),
        "location": candidate.ats_location,
        "remote_hint": candidate.ats_remote_hint,
    }
    try:
        job = parse_ats_page(page, ats_hints=ats_hints if use_hints else None)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return PostingFetch(error={"url": url, "error": f"extract_failed: {exc!r}"})
    job.title, job.company, job.location = clean_text(job.title), clean_text(job.company), clean_text(job.location)
    board_title = clean_text(candidate.ats_title) if candidate.source_type == "ats_api" else ""
    if board_title and domain_of(normalize_url(final_url)) != domain_of(url):
        # A board link that redirected to the company's own site: that site's <title> is often a marketing
        # line, so the ATS listing's title names the posting.
        job.title = board_title
    job.apply_url = normalize_url(final_url)
    job.domain = domain_of(job.apply_url)
    job, gh_enriched = _greenhouse_api_enrich(candidate, job, client)
    workable_job = _workable_api_enrich(candidate, job, client)
    workable_enriched, job = workable_job is not job, workable_job
    job, wd_enriched = _workday_api_enrich(candidate, job, client)
    if not wd_enriched:
        _spell_workday_url(job, url)
    job, bamboo_enriched = _bamboohr_api_enrich(candidate, job, client)
    enriched = gh_enriched or workable_enriched or wd_enriched or bamboo_enriched
    if job.apply_url == normalize_url(final_url):  # an enricher's posting URL is kept as is
        job.apply_url = resolve_apply_url(candidate, final_url, page.canonical_url, allowed_domains)
        job.domain = domain_of(job.apply_url)
    if not enriched and redirected_to_home_page(url, final_url):
        # A posting link that lands on a site's home page (the vendor's marketing site, a careers root) and no
        # vendor API answered for it: the posting is gone, and that page's text would be stored as the job's.
        return PostingFetch(error={"url": url, "error": "redirected_to_home_page", "final_url": final_url,
                                   "status": status})
    if not enriched:
        job = recover_structured_body(page, job)
        recovered = recover_listing_body(candidate, page, job)
        if recovered is not job:
            return PostingFetch(job=recovered, ats_fingerprint=True)
    if not enriched and (reason := unusable_page_reason(html, job)):
        return PostingFetch(error={"url": url, "error": reason, "status": status})  # left for the agent to open
    if not enriched and (is_bodiless_workday_posting(url, job) or _is_empty_posting_page(url, job)):
        return PostingFetch(error={"url": url, "error": "js_shell", "status": status})
    return PostingFetch(job=job, ats_fingerprint=bool(gh_enriched or wd_enriched or bamboo_enriched
                                                      or has_ats_fingerprint(html)))


def _is_empty_posting_page(url: str, job: ExtractedJob) -> bool:
    """True when a script renders the posting and the page text is only its title (Workable without an API answer) or a
    placeholder title over a site footer (Dayforce): nothing says what the job is or whether it is open."""
    body, title = clean_text(job.body_text), clean_text(job.title).casefold()
    if _host_is(urlsplit(url).hostname or "", "workable.com"):
        empty = len(body) < SHELL_TEXT_LIMIT
    else:
        empty = title in _PLACEHOLDER_TITLES and len(body) < PLACEHOLDER_BODY_LIMIT
    # A short closure notice is evidence, not an empty page.
    return empty and is_open_status_ok(body, job.apply_available, job.is_open_hint, expired=job.valid_through_expired)


def is_bodiless_workday_posting(url: str, job: ExtractedJob) -> bool:
    """True for a Workday posting page with no text: Workday renders postings with scripts.

    With no API answer such a row has nothing to judge, and the E16 judge found the ones shown as unsure closed.
    It becomes a ``js_shell`` fetch failure for the agent to open, like other script-rendered pages. A short
    closure notice ("This job is no longer available.") is evidence, not an empty page: it stays a closed job.
    """
    body = (job.body_text or "").strip()
    if not posting_hints_from_url(url)[0] or len(body) >= SHELL_TEXT_LIMIT:
        return False
    return is_open_status_ok(body, job.apply_available, job.is_open_hint, expired=job.valid_through_expired)


def _pause_remaining(client, vendor: str | None) -> float | None:
    budget = getattr(client, "vendor_budget", None)
    return budget.pause_remaining(vendor) if budget is not None and vendor else None


def _wait_out_pause(client, vendor: str | None, waited: dict[str, float]) -> None:
    """Wait for ``vendor``'s pause to end, sharing ``MAX_PAUSE_WAIT`` between all its deferred pages; a pause longer
    than what is left of that wait is not waited for (its pages would still be refused)."""
    left = _pause_remaining(client, vendor)
    allowance = MAX_PAUSE_WAIT - waited.get(vendor or "", 0.0)
    if left and left + 0.5 <= allowance:
        waited[vendor or ""] = waited.get(vendor or "", 0.0) + left + 0.5
        client.wait(left + 0.5)


def posting_row(candidate: CandidateUrl, job: ExtractedJob, identity: str, *, ats_fingerprint: bool) -> dict:
    """Write the interpreted job, without duplicating transient board or feed listing fields."""
    return {"candidate": candidate.model_dump(mode="json", exclude=BOARD_LISTING_FIELDS | {"feed_valid_through"}),
            "job": job.model_dump(mode="json"), "identity_key": identity, "ats_fingerprint": ats_fingerprint}


def _listed_posting_row(
    candidate: CandidateUrl, identity: str, allowed_domains: list[str], *, allow_fallback: bool = False,
) -> dict | None:
    """The posting row of a candidate its listing fully described (no request), else ``None``.

    Greenhouse, Lever and Ashby supply board listings. Himalayas and Teaching Vacancies supply feeds without an ATS
    fingerprint (``stages.feed_listing``).
    """
    if (job := feed_listing_job(candidate)) is not None:
        return posting_row(candidate, job, identity, ats_fingerprint=False)
    job = board_listing_job(candidate, allow_fallback=allow_fallback)
    if job is None:
        return None
    job.apply_url = resolve_apply_url(candidate, job.apply_url, None, allowed_domains)
    job.domain = domain_of(job.apply_url)
    return posting_row(candidate, job, identity, ats_fingerprint=True)


def fetch(run_id: str) -> dict:
    """Fetch candidate job pages for ``run_id``, parse postings, and record outcomes."""
    runs.require_stage(run_id, "fetch")
    run = runs.begin_fetch(run_id)
    out_dir = runs.run_dir(run_id)
    max_pages = run["settings"]["max_pages"]
    # Per-host caps limit seeds per API host in discovery, not page fetching: shared ATS hosts are bounded by max_pages.
    client = client_for_run(
        run, max_requests_per_host=max_pages, block_threshold=HOST_BLOCK_THRESHOLD, stage="fetch",
        challenge_detector=strict_challenge_html,
    )
    allowed_domains = load_allowed_domains()
    successfactors_pages = successfactors_pages_for_inventory()
    robots = RobotsCache()

    unique: list[tuple[CandidateUrl, str]] = []
    seen: set[str] = set()
    for row in runs.read_jsonl(out_dir / "candidates.jsonl"):
        candidate = CandidateUrl.model_validate(row)
        identity = canonical_job_identity(
            candidate.source_url, source_type=candidate.source_type, source_key=candidate.source_key
        ).identity_key
        if identity in seen:
            continue
        seen.add(identity)
        unique.append((candidate, identity))

    # The profile's role family first: if ``max_pages`` is hit, the least relevant candidates are the ones capped.
    queue = deque(fetch_order(unique, RoleFamilyTitles.from_profile(run.get("profile_snapshot")).matches))
    local_titles = explicit_local_titles(run.get("profile_snapshot") or {})
    done = fetch_progress.load_progress(out_dir)  # outcomes of an earlier fetch of this run that was cut short
    resumed = 0
    deferred: set[str] = set()
    waited: dict[str, float] = {}  # seconds fetch already waited for each vendor's pause
    capped: list[tuple[CandidateUrl, str]] = []
    # Page slots: every candidate takes one, except those skipped without a request because their ATS vendor is
    # blocked or out of budget for this run; their slot goes to the next candidate instead of being wasted.
    slots = 0
    postings: list[dict] = []
    errors: list[dict] = []
    skipped_hosts: set[str] = set()
    skipped_vendors: set[str] = set()
    # Resolve unrequested board rows only after every other source has had its ordinary turn, including paused
    # vendors. Keep each original error unless a valid listing actually fits into a spare slot.
    skipped_listings: dict[int, tuple[CandidateUrl, str]] = {}
    budget_spent = nav_stopped = False
    attempted = nav_failures = 0
    while queue:
        candidate, identity = queue.popleft()
        url = candidate.normalized_url
        if slots >= max_pages:
            capped.append((candidate, identity))
            continue
        slots += 1
        # Direct URL submissions replace derived links, with different evidence and redirect policy.
        checkpoint = fetch_progress.checkpoint_key(candidate, identity)
        if (previous := done.get(checkpoint)) is not None:
            resumed += 1
            (postings if "posting" in previous else errors).append(previous.get("posting") or previous["error"])
            continue
        # Reusing a Lever page early could displace another source when the queue exceeds the page cap.
        direct = (candidate.matched_vendor != "lever" or not candidate.board_text
                  or (len(unique) <= max_pages and "lever" not in client.vendors_blocked()
                      and client.vendor_allowance("lever") != 0))
        if direct and (listed := _listed_posting_row(candidate, identity, allowed_domains)) is not None:
            # The board listing already gave the posting: no request, so no budget or failure stop applies.
            postings.append(listed)
            fetch_progress.record_posting(out_dir, checkpoint, listed)
            continue
        if nav_stopped:
            errors.append({"url": url, "error": "skipped_navigation_failures"})
            continue
        if budget_spent:
            errors.append({"url": url, "error": "skipped_request_budget_exhausted"})
            continue
        if candidate.domain in skipped_hosts:
            errors.append({"url": url, "error": "skipped_host_budget_exhausted"})
            continue
        if (vendor := client.vendor_for(candidate.domain)) in skipped_vendors:
            if vendor == candidate.matched_vendor and candidate.board_text:
                skipped_listings[len(errors)] = (candidate, identity)
            errors.append({"url": url, "error": "skipped_vendor_budget_exhausted", "vendor": vendor})
            slots -= 1
            continue
        if identity in deferred:
            _wait_out_pause(client, vendor, waited)
        attempted += 1
        requests_before = client.requests_made
        try:
            result = fetch_posting(candidate, client, allowed_domains,
                                   successfactors_pages=successfactors_pages, robots=robots)
        except VendorBlocked as exc:
            # Any tenant of this vendor answered 429/403 too often in this run: no request was sent.
            slots -= 1
            attempted -= 1  # no request was sent: not an attempt for the navigation-failure stop
            if identity not in deferred and _pause_remaining(client, exc.vendor) is not None:
                deferred.add(identity)  # only paused: retried after the other pages
                queue.append((candidate, identity))
                continue
            errors.append({"url": url, "error": "vendor_blocked", "vendor": exc.vendor})
            continue
        except RequestBudgetExceeded as exc:
            attempted -= 1  # refused before sending
            if exc.scope == "host":
                skipped_hosts.add(exc.host or candidate.domain)
                errors.append({"url": url, "error": f"host_budget_exhausted: {exc.host}"})
            elif exc.scope == "vendor":
                skipped_vendors.add(exc.vendor)
                # Rejections during a redirect or retry may follow a response from the posting page.
                if (exc.vendor == vendor == candidate.matched_vendor and candidate.board_text
                        and client.requests_made == requests_before):
                    skipped_listings[len(errors)] = (candidate, identity)
                errors.append({"url": url, "error": f"vendor_budget_exhausted: {exc.vendor}", "vendor": exc.vendor})
                slots -= 1
            else:
                budget_spent = True
                errors.append({"url": url, "error": "request_budget_exhausted"})
            continue
        if not result.sent:
            attempted -= 1
        if result.navigation_failure:
            nav_failures += 1
            nav_stopped = should_stop_on_nav_failures(nav_failures, attempted)
        if result.job is None:
            errors.append(result.error)
            fetch_progress.record_error(out_dir, checkpoint, result.error)
            continue
        postings.append(posting_row(candidate, result.job, identity, ats_fingerprint=result.ats_fingerprint))
        if origin := title_options.local_title_evidence(candidate, result.job, local_titles):
            postings[-1]["local_title_evidence"] = origin
        fetch_progress.record_posting(out_dir, checkpoint, postings[-1])

    recovered: set[int] = set()
    for index, (candidate, identity) in skipped_listings.items():
        if slots >= max_pages:
            break
        if (listed := _listed_posting_row(candidate, identity, allowed_domains, allow_fallback=True)) is not None:
            postings.append(listed)
            recovered.add(index)
            slots += 1
    errors = [error for index, error in enumerate(errors) if index not in recovered]

    runs.invalidate_stages(run_id, "fetch", "filter", "evaluate", "finalize")
    (out_dir / "evaluations.jsonl").unlink(missing_ok=True)
    # Written even when empty, so ``diagnose`` can tell a capped candidate from one added after fetch ran.
    runs.write_jsonl(out_dir / "fetch_capped.jsonl", [
        {"url": candidate.normalized_url, "identity_key": identity, "source_key": candidate.source_key,
         "error": "max_pages_limit"}
        for candidate, identity in capped
    ])
    runs.write_jsonl(out_dir / "postings.jsonl", postings)
    runs.write_jsonl(out_dir / "fetch_errors.jsonl", errors)
    runs.mark_stage(run_id, "fetch")
    fetch_progress.clear_progress(out_dir)
    summary = {"fetched": len(postings), "failed": len(errors), "capped": len(capped),
               "navigation_failures": nav_failures, "requests": client.requests_made,
               "requests_by_domain": top_hosts(client.requests_by_host()),
               "requests_by_vendor": dict(sorted(client.requests_by_vendor().items())),
               "vendors_blocked": client.vendors_blocked()}
    if client.denied_hosts:
        summary["denied_hosts"] = sorted(client.denied_hosts)
    if nav_stopped:
        summary["stopped"] = "navigation_failures"
    if resumed:
        summary["resumed"] = resumed
    return summary
