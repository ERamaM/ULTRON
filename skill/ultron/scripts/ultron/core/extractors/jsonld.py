"""schema.org ``JobPosting`` data embedded in pages: JSON-LD, Microdata and deadline verification."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from itertools import islice
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ultron.core.extractors.microdata import has_jobposting, single_posting
from ultron.core.extractors.page_title import url_slug_title_line
from ultron.core.extractors.text import collapse_whitespace as clean_text
from ultron.core.extractors.text import dedupe_join, html_to_text, looks_remote_workplace, same_text
from ultron.core.job_identity import canonical_job_identity, has_requisition_query
from ultron.core.json_walk import iter_json_dicts, load_json_or_none


def _json_load_loose(raw: str) -> object | None:
    text = str(raw or "").strip()
    if not text:
        return None
    return load_json_or_none(text)


def _iter_json_nodes(node: object) -> Iterable[dict]:
    return iter_json_dicts(node)


def _schema_type_leaf(value: object) -> str:
    token = str(value).strip().lower() if value is not None else ""
    cut = max(token.rfind("/"), token.rfind("#"))
    if cut < 0:
        return token
    return token[cut + 1 :]


def iter_jobposting_nodes(soup: BeautifulSoup) -> Iterable[dict]:
    """Yield schema.org JobPosting nodes embedded in JSON-LD script elements."""
    scripts = soup.find_all("script", attrs={"type": "application/ld+json"})
    for script in scripts:
        raw = script.string or script.get_text(" ", strip=True)
        payload = _json_load_loose(raw)
        if payload is None:
            continue
        yield from jobposting_nodes(payload)


def jobposting_nodes(payload: object) -> Iterable[dict]:
    """Yield JobPosting records from a decoded JSON-LD document in source traversal order."""
    for node in _iter_json_nodes(payload):
        type_raw = node.get("@type")
        candidates = type_raw if isinstance(type_raw, list) else (type_raw,)
        if any(_schema_type_leaf(item) == "jobposting" for item in candidates):
            yield node


# Values some ATSs (iCIMS: "UNAVAILABLE") write into schema.org fields they have no data for.
_SCHEMA_PLACEHOLDERS = frozenset({"unavailable", "not available", "n/a", "na", "none", "null", "undefined", "-"})


def _schema_text(value: object) -> str:
    """Cleaned schema.org text; ``""`` for a placeholder that stands for a missing value."""
    text = clean_text(str(value or ""))
    return "" if text.casefold() in _SCHEMA_PLACEHOLDERS else text


def _extract_company_from_jobposting(job: dict) -> str:
    hiring_org = job.get("hiringOrganization")
    if isinstance(hiring_org, dict):
        return _schema_text(hiring_org.get("name"))
    return _schema_text(hiring_org)


def _extract_location_parts(value: object) -> list[str]:
    parts: list[str] = []
    if isinstance(value, dict):
        address = value.get("address")
        if isinstance(address, (str, list)):
            # schema.org allows the address as Text or as several PostalAddress values.
            parts.extend(_extract_location_parts(address))
        else:
            source = address if isinstance(address, dict) else value
            for key in ("addressLocality", "addressRegion", "addressCountry", "streetAddress"):
                raw = source.get(key)
                # schema.org allows typed values such as {"@type": "Country", "name": "ES"}.
                if isinstance(raw, dict):
                    raw = raw.get("name")
                data = _schema_text(raw)
                if data:
                    parts.append(data)
        name = _schema_text(value.get("name"))
        if name:
            parts.append(name)
    elif isinstance(value, list):
        for item in value:
            parts.extend(_extract_location_parts(item))
    elif value and (data := _schema_text(value)):
        parts.append(data)
    return parts


# A posting with several offices keeps this many of them, each with up to three address parts.
_MAX_PLACES = 5
_PARTS_PER_PLACE = 3


def _location_text(job: dict, applicant: list[str]) -> str:
    """The posting's place, then its ``applicant`` locations; each office keeps its own city and country."""
    places = job.get("jobLocation")
    if not isinstance(places, list) or len(places) < 2:
        return dedupe_join([*_extract_location_parts(places), *applicant], limit=_PARTS_PER_PLACE)
    parts: list[str] = []
    for group in [*(_extract_location_parts(place) for place in places[:_MAX_PLACES]), applicant]:
        parts.extend(dedupe_join(group, limit=_PARTS_PER_PLACE).split(" | "))
    return dedupe_join(parts, limit=_PARTS_PER_PLACE * (_MAX_PLACES + 1))


def _structured_fields_from_node(job: dict) -> dict[str, str]:
    title = clean_text(str(job.get("title") or ""))
    company = _extract_company_from_jobposting(job)
    applicant_locations = _extract_location_parts(job.get("applicantLocationRequirements"))
    location = _location_text(job, applicant_locations)

    remote_bits: list[str] = []
    location_type = clean_text(str(job.get("jobLocationType") or ""))
    if "telecommute" in location_type.lower():
        remote_bits.append("Remote")
    if looks_remote_workplace(location):
        remote_bits.append(location)
    remote_text = dedupe_join(remote_bits, limit=2)

    # datePosted is the publication date; validThrough is the application
    # deadline and must NOT be used as the posting date. It is kept separately
    # and only used to detect expired postings (see valid_through_expired).
    posting_date = clean_text(str(job.get("datePosted") or ""))
    updated_at = clean_text(str(job.get("dateModified") or ""))
    valid_through = job.get("validThrough")
    description = job.get("description")
    return {
        "title": title,
        "company": company,
        "location": location,
        "applicant_locations": dedupe_join(applicant_locations, limit=len(applicant_locations)),
        "remote_text": remote_text,
        "posting_date": posting_date,
        "updated_at": updated_at,
        "valid_through": valid_through.strip() if isinstance(valid_through, str) else "",
        "description": description if isinstance(description, str) else "",
    }


# Dates before this year are placeholders (epoch zero, 1900-01-01), never real deadlines.
_MIN_VALID_THROUGH_YEAR = 2000


def _is_date_only(raw: str) -> bool:
    try:
        date.fromisoformat(raw)
    except ValueError:
        return False
    return True


# An RFC 3339 / ISO 8601 date-time is at most ~35 characters; longer values come from untrusted pages and are
# ignored before any string processing.
_MAX_VALID_THROUGH_CHARS = 64


def valid_through_expired(value: str, *, now: datetime | None = None) -> bool:
    """True only when a structured ``validThrough`` parses to a deadline in the past.

    A date-only value counts through the end of that UTC day. Naive date-times
    are read as UTC. Missing, unparseable or placeholder values never expire a
    posting: bad data must not drop a job.
    """
    if not isinstance(value, str) or len(value) > _MAX_VALID_THROUGH_CHARS:
        return False
    raw = value.strip()
    if not raw:
        return False
    if raw[-1] in "Zz":  # only a terminal UTC designator
        raw = raw[:-1] + "+00:00"
    try:
        deadline = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if deadline.year < _MIN_VALID_THROUGH_YEAR:
        return False
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    if _is_date_only(raw):
        try:
            deadline += timedelta(days=1)
        except OverflowError:
            return False
    return deadline <= (now or datetime.now(UTC))




_MAX_IDENTITY_URL_CHARS = 2048  # posting URLs come from untrusted pages; longer ones are never parsed


def _posting_identity(url: str) -> str:
    """Identity of the posting a URL points at; keeps job-identifying query parameters such as ``gh_jid``.

    An overlong URL gets no identity (``""``), so it never matches the page and its query is never parsed.
    """
    if len(url) > _MAX_IDENTITY_URL_CHARS:
        return ""
    try:
        return canonical_job_identity(url).identity_key
    except (ValueError, TypeError):
        return ""


# At most this many JobPosting node URLs are canonicalized per page. A page with more never yields deadline
# evidence (validThrough is ignored), so a hostile page cannot make identity matching slow, and an uncertain
# match never drops a posting.
_MAX_IDENTITY_CHECKS = 50


def _node_identity(raw: object, page_url: str) -> str:
    """Resolve the same bounded posting identity for metadata and for its description."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > _MAX_IDENTITY_URL_CHARS:
        return ""
    try:
        resolved = urljoin(page_url, raw.strip())
    except ValueError:
        return ""
    return _posting_identity(resolved)


def _retain_limits(primary: dict[str, str], other: dict | None) -> dict[str, str]:
    # Only two independently URL-matched records may corroborate restrictions on the same job.
    if not other or not other.get("url") or not same_text(primary["title"], other["title"]):
        return primary
    second = _structured_fields_from_node(other)
    if primary["company"] and second["company"] and not same_text(primary["company"], second["company"]):
        return primary
    if valid_through_expired(second["valid_through"]):
        primary["valid_through"] = second["valid_through"]
    if not primary["applicant_locations"]:
        primary["applicant_locations"] = second["applicant_locations"]
    return primary


def extract_structured_fields(soup: BeautifulSoup, page_url: str | None = None, *,
                              corroboration: dict | None = None) -> dict[str, str]:
    """Read structured facts from this posting or a JobPosting without a URL."""
    fallback: dict[str, str] = {}
    page_identity = _posting_identity(page_url) if page_url else ""
    identity_checks = 0
    for job in iter_jobposting_nodes(soup):
        node_url = job.get("url")
        if page_url and isinstance(node_url, str) and node_url.strip():
            identity_checks += 1
            if (
                page_identity and identity_checks <= _MAX_IDENTITY_CHECKS
                and _node_identity(node_url, page_url) == page_identity
            ):
                return _retain_limits(_structured_fields_from_node(job), corroboration)
            continue
        if not fallback.get("title"):
            fields = _structured_fields_from_node(job)
            if fields.get("title") or not fallback:
                fallback = fields
            if not page_url and fields.get("title"):
                return fields
    if identity_checks > _MAX_IDENTITY_CHECKS and fallback.get("valid_through"):
        fallback["valid_through"] = ""  # too many postings to tell which deadline belongs to the page
    return fallback


# A metadata fallback must be able to identify a specific vacancy. An employer's index may have dozens of
# JobPosting nodes, all with links back to the same list. Do not recover any body on oversized lists.
_MAX_DESCRIPTION_HTML = 120000


def _requisition_matches(identifier: object, last: str) -> bool:
    """A sole URL-less posting can identify itself by the last component of the vacancy route."""
    if isinstance(identifier, dict):
        identifier = identifier.get("value")
    if not isinstance(identifier, str | int):
        return False
    value = str(identifier).strip()
    if not 4 <= len(value) <= 128 or not any(c.isdigit() for c in value):
        return False
    return last == value or last.endswith("_" + value)


def _unlinked_job(
    node: dict, last: str, *, named: bool, query: str, vendor_detail: bool,
) -> dict | None:
    if "identifier" in node:
        return node if not query and _requisition_matches(node["identifier"], last) else None
    if vendor_detail or (named and not query):
        return node
    return None


def _bound_microdata(soup: BeautifulSoup, page_url: str) -> dict | None:
    if len(page_url) > _MAX_IDENTITY_URL_CHARS or "#" in page_url:
        return None
    job = single_posting(soup, page_url)
    if not job:
        return None
    page = canonical_job_identity(page_url)
    if page.fallback_reason:
        return None
    parsed = urlsplit(page.canonical_url)
    last = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    named = bool(url_slug_title_line(page.canonical_url, (job["title"],)))
    if "url" not in job:
        return _unlinked_job(job, last, named=named, query=parsed.query, vendor_detail=False)
    if _node_identity(job["url"], page_url) != page.identity_key:
        return None
    if not _detail_route(page.identity_key, named, parsed.query, last):
        return None
    return job


def _detail_route(identity: str, named: bool, query: str, last: str) -> bool:
    return (not identity.startswith("url:") or named or has_requisition_query(query)
            or any(c.isdigit() for c in last))


def posting_fields(soup: BeautifulSoup, page_url: str) -> tuple[dict[str, str], str]:
    """Prefer JSON-LD and otherwise read one URL-bound Microdata item, retaining provenance."""
    job = _bound_microdata(soup, page_url)
    fields = extract_structured_fields(soup, page_url, corroboration=job)
    if fields:
        return fields, "jsonld"
    if job:
        return _structured_fields_from_node(job), "microdata"
    return {}, "unknown"


def _description_node(
    soup: BeautifulSoup, page_url: str, title: str, *, vendor_detail: bool,
) -> dict | None:
    if len(page_url) > _MAX_IDENTITY_URL_CHARS or "#" in page_url:
        return None
    page = canonical_job_identity(page_url)
    if page.fallback_reason:
        return None
    nodes = list(islice(iter_jobposting_nodes(soup), _MAX_IDENTITY_CHECKS + 1))
    if not nodes:
        return _bound_microdata(soup, page_url)
    if len(nodes) > _MAX_IDENTITY_CHECKS:
        return None

    parsed = urlsplit(page.canonical_url)
    last = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    named = bool(url_slug_title_line(page.canonical_url, (title,)))
    vendor_id = not page.identity_key.startswith("url:")
    if len(nodes) == 1 and nodes[0].get("url") in (None, ""):
        return _unlinked_job(nodes[0], last, named=named, query=parsed.query, vendor_detail=vendor_detail and vendor_id)

    if not _detail_route(page.identity_key, named, parsed.query, last):
        return None
    matches = [node for node in nodes if _node_identity(node.get("url"), page_url) == page.identity_key]
    if len(matches) != 1 or "#" in matches[0]["url"]:
        return None
    return matches[0]


def matches_empty_board_posting(html: str, page_url: str, title: str, company: str) -> bool:
    """Check that any structured data belongs to this board vacancy and contains no competing description."""
    lowered = html.lower()
    has_jsonld = "application/ld+json" in lowered
    if not has_jsonld and "itemscope" not in lowered:
        return True
    soup = BeautifulSoup(html, "html.parser")
    if not has_jsonld and not has_jobposting(soup):
        return True
    node = _description_node(soup, page_url, title, vendor_detail=True)
    if not node or node.get("description") or node.get("url") not in (None, "", page_url):
        return False
    employer = _extract_company_from_jobposting(node)
    return same_text(_schema_text(node.get("title")), title) and (not employer or same_text(employer, company))


def verified_description(
    soup: BeautifulSoup, page_url: str, title: str, *, vendor_detail: bool = False,
) -> str:
    """Read the plain-text description only when one JobPosting identifies the selected vacancy."""
    node = _description_node(soup, page_url, title, vendor_detail=vendor_detail)
    if not node or not isinstance(node.get("title"), str) or not title:
        return ""
    if not same_text(title, _schema_text(node["title"])):
        return ""
    description = node.get("description")
    if not isinstance(description, str) or len(description) > _MAX_DESCRIPTION_HTML:
        return ""
    return html_to_text(description)
