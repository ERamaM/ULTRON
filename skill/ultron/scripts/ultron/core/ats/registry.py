"""ATS vendor specifications binding seed URL extractors and posting page parsers."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from ultron.core.ats.board_policy import board_is_valid
from ultron.core.ats.clients.candidatemanager import candidatemanager_board_from_url
from ultron.core.ats.clients.occupop import API_HOST as OCCUPOP_API_HOST
from ultron.core.ats.vendors import (
    VENDOR_DATA_BY_NAME,
    AtsVendorData,
    AtsVendorName,
    canonical_domain_for_vendor,
    domain_matches,
    match_vendor_by_domain,
    match_vendor_by_fingerprint,
)
from ultron.core.extractors.base import parse_generic
from ultron.core.extractors.parser_factory import ParserFn, parser_for_vendor
from ultron.core.models import AtsBoardSeed, ExtractedJob, JobRawPage
from ultron.infra.urlpolicy import URLRejected, admit_url

SeedExtractorFn = Callable[[str, str], str | None]
# Board identifiers kept in their original case: Workday site segments, Occupop share tokens, CandidateManager ids,
# and Lever board tokens (its postings API matches them case-sensitively). Seed identity still folds Lever's case.
CASE_SENSITIVE_BOARD_VENDORS = frozenset({"workday", "occupop", "candidatemanager", "lever"})
_OPAQUE_BOARD_VENDORS = frozenset({"occupop", "candidatemanager"})

GENERIC_LABELS = {
    "api",
    "www",
    "jobs",
    "job",
    "careers",
    "career",
    "developer",
    "developers",
    "docs",
    "apply",
    "app",
    "global",
    "international",
    "status",
    "support",
    "eu",
    "emea",
    "us",
    "uk",
    "en",
    "en-us",
    "de",
    "fr",
    "es",
}
GENERIC_BOARD_IDENTIFIERS = {
    "jobs",
    "job",
    "career",
    "careers",
    "apply",
    "app",
    "team",
    "company",
    "companies",
    "global",
    "international",
    "eu",
    "emea",
    "uk",
    "us",
    "default",
    # Marketing-site path segments that must never be minted as board tokens
    # (e.g. greenhouse.io/customers, www.icims.com/products).
    "customers",
    "customer-stories",
    "blog",
    "pricing",
    "about",
    "about-us",
    "product",
    "products",
    "solutions",
    "resources",
    "press",
    "news",
    "events",
    "partners",
    "legal",
    "privacy",
    "terms",
    "contact",
    "demo",
    "platform",
    "integrations",
    "developers",
    "docs",
    "login",
    "signup",
}
GREENHOUSE_RESERVED = {"integrations", "api", "embed", "jobs", "job", "blog", "developers", "docs", "about"}
# Hosts that actually serve Greenhouse job boards. The bare apex / www hosts
# (greenhouse.io, www.greenhouse.io) are marketing pages, not boards.
GREENHOUSE_BOARD_HOSTS = (
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "boards.eu.greenhouse.io",
    "job-boards.eu.greenhouse.io",
)
# Fixed public ATS origins eligible for opt-in HTTPS proxy fallback on local DNS failure.
# Never includes tenant subdomains or suffix matches.
PROXY_ATS_HOSTS: frozenset[str] = frozenset({
    "api.ashbyhq.com",
    "jobs.ashbyhq.com",
    "boards-api.greenhouse.io",
    "boards-api.eu.greenhouse.io",
    *GREENHOUSE_BOARD_HOSTS,
    "api.lever.co",
    "api.eu.lever.co",
    "jobs.lever.co",
    "jobs.eu.lever.co",
})
BOARD_IDENTIFIER_RE = re.compile(r"[^a-zA-Z0-9_.:/-]+")
# CandidateManager hosts its boards on the www host; its seed extractor accepts only board paths.
_WWW_BOARD_VENDORS = frozenset({"candidatemanager"})


@dataclass(frozen=True, slots=True)
class AtsVendorSpec:
    """Runtime vendor specification combining metadata, seed extractor, and parser."""
    data: AtsVendorData
    seed_extractor: SeedExtractorFn | None
    parser: ParserFn = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parser", parser_for_vendor(self.data.name))

    @property
    def name(self) -> AtsVendorName:
        """Return the canonical vendor identifier."""
        return self.data.name

    @property
    def canonical_domain(self) -> str:
        """Return the vendor's primary domain."""
        return self.data.canonical_domain

    @property
    def supports_dynamic_fallback(self) -> bool:
        """Return True if this vendor can fall back to generic page parsing."""
        return self.data.supports_dynamic_fallback

    @property
    def domains(self) -> tuple[str, ...]:
        """Return known host suffixes associated with this vendor."""
        return self.data.domains


def _normalize_board_identifier(raw: str, *, preserve_case: bool = False) -> str:
    text = str(raw or "").strip()
    if not preserve_case:
        # Most vendors use case-insensitive board tokens; Workday CXS site
        # segments are case-sensitive and must keep their original case.
        text = text.lower()
    clean = BOARD_IDENTIFIER_RE.sub("", text).strip("/")
    if not clean:
        return ""
    if clean.lower() in GENERIC_BOARD_IDENTIFIERS:
        return ""
    return clean


def _host_prefix_labels(host: str, suffix: str) -> list[str] | None:
    """Host labels left of a vendor domain suffix, or None when host doesn't match."""
    if not domain_matches(host, suffix):
        return None
    prefix = host[: len(host) - len(suffix)].strip(".")
    return [label for label in prefix.split(".") if label]


def _is_marketing_vendor_host(host: str, suffix: str) -> bool:
    """True for the bare apex or www host of a vendor domain (marketing site, not a board)."""
    labels = _host_prefix_labels(host, suffix)
    return labels is not None and (not labels or labels == ["www"])


def _non_generic_host_labels(host: str) -> list[str]:
    labels: list[str] = []
    for label in str(host or "").strip().lower().split("."):
        if not label or label in GENERIC_LABELS:
            continue
        labels.append(label)
    return labels


def _slugify_company(value: str) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    raw = raw.replace("&", " and ")
    raw = re.sub(r"[^a-z0-9\s\-_.]", " ", raw)
    parts = [part for part in re.split(r"[\s._-]+", raw) if part]
    return "-".join(parts)


_WORKDAY_SITE_WORDS = frozenset({"careers", "career", "jobs", "job", "external", "site", "search", "en", "us"})


def _workday_site_name(board_identifier: str) -> str:
    """"Samsung" from "sec.wd3.myworkdayjobs.com/pt-BR/Samsung_Careers": the site name without careers words."""
    site = board_identifier.rstrip("/").rsplit("/", 1)[-1]
    words = [word for word in re.split(r"[-_\s]+|(?<=[a-z])(?=careers$)", site) if word]
    kept = [word for word in words if word.lower() not in _WORKDAY_SITE_WORDS]
    if not kept:  # a generic site ("External"): the tenant names the employer
        kept = [_workday_tenant(board_identifier)]
    return " ".join(kept).title()


def _workday_tenant(board_identifier: str) -> str:
    """The tenant: after ``recruiting`` on a shared host ("wd3.myworkdaysite.com/recruiting/acme/External"),
    else the host's first label ("acme.wd5.myworkdayjobs.com/External")."""
    parts = board_identifier.split("/")
    if "recruiting" in parts[1:-1]:
        return parts[parts.index("recruiting", 1) + 1]
    return parts[0].split(".", 1)[0]


# A vendor's numeric disambiguator after a name of at least four letters: "bask-health-1", "netcompany1",
# "soprasteria1" (campaign C25). One digit only, so "plus500" or "web3" keep their numbers.
_BOARD_SUFFIX_RE = re.compile(r"(?<=[a-z]{4})[-_]?\d$")


def _board_slug_name(board_slug: str) -> str:
    """A display name from a board slug, without a vendor's numeric disambiguator ("bask-health-1" → "Bask Health")."""
    return _BOARD_SUFFIX_RE.sub("", board_slug).replace("-", " ").replace("_", " ").strip().title()


# A company name longer than this is a sentence pasted into the name field (a feed row's "At Acme we are looking
# for a Data Engineer with K8s expertise - https://jobs.lever.co/acme/..."), never an employer's name.
_MAX_COMPANY_NAME_WORDS = 8
_MAX_COMPANY_NAME_CHARS = 80


def plausible_company_name(name: str) -> bool:
    """Whether ``name`` can be an employer's name: not empty, no URL, at most a few words.

    Campaign ab-fin5 stored a feed row's whole sentence with a posting link as a seed's company name.
    """
    text = str(name or "").strip()
    lowered = text.lower()
    return (bool(text) and "://" not in lowered and "www." not in lowered
            and len(text) <= _MAX_COMPANY_NAME_CHARS and len(text.split()) <= _MAX_COMPANY_NAME_WORDS)


def board_display_name(board_identifier: str) -> str:
    """The company name a board identifier spells ("acme-labs-2" gives "Acme Labs"), for a seed without one."""
    return _simple_company("", board_identifier)


def _simple_company(seed_company: str, board_identifier: str) -> str:
    company_hint = str(seed_company or "").strip()
    if not plausible_company_name(company_hint):
        company_hint = ""
    host = board_identifier.split("/", 1)[0].lower()
    if not company_hint and "/" in board_identifier and (
        domain_matches(host, "myworkdayjobs.com") or domain_matches(host, "myworkdaysite.com")
    ):
        return _workday_site_name(board_identifier)  # a Workday host path spells no name before its site
    if not company_hint:
        return _board_slug_name(board_identifier)
    if "." in host:
        # A host-style board (Workday, Taleo, iCIMS) spells a hostname, never a better name than the hint.
        return company_hint
    company_slug = _slugify_company(company_hint)
    board_slug = _slugify_company(board_identifier.split("/", 1)[0])
    if (
        company_slug
        and board_slug
        and (company_slug == board_slug or company_slug in board_slug or board_slug in company_slug)
    ):
        return company_hint
    return _board_slug_name(board_identifier.split("/", 1)[0])


def _greenhouse_seed(url: str, company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    parts = [part.strip().lower() for part in parsed.path.split("/") if part.strip()]
    params = parse_qs(parsed.query)
    if any(domain_matches(host, item) for item in GREENHOUSE_BOARD_HOSTS) and parts:
        candidate = parts[0]
        if candidate not in GREENHOUSE_RESERVED:
            return _normalize_board_identifier(candidate)
    if domain_matches(host, "greenhouse.io"):
        # Embed URLs (boards.greenhouse.io/embed/job_board?for=acme&token=...)
        # carry the authoritative board token in the "for" query param.
        for key in ("for", "token"):
            values = params.get(key) or []
            candidate = str(values[0]).strip().lower() if values else ""
            if not candidate or candidate.isdigit():
                continue
            normalized = _normalize_board_identifier(candidate)
            if normalized and normalized not in GREENHOUSE_RESERVED:
                return normalized
    jid_values = params.get("gh_jid") or (params.get("jobid") if domain_matches(host, "greenhouse.io") else None) or [""]
    gh_jid = jid_values[0].strip()
    if gh_jid:
        candidates: list[str] = []
        if company_hint:
            candidates.append(_slugify_company(company_hint))
        candidates.extend(_non_generic_host_labels(host))
        for candidate in candidates:
            normalized = _normalize_board_identifier(candidate)
            if normalized and normalized not in GREENHOUSE_RESERVED:
                return normalized
    return None


def _api_path_board(parts: list[str], prefix: tuple[str, ...]) -> str:
    """The tenant segment after a vendor API path ``prefix`` ("/v0/postings/<board>"), else "" (never a board)."""
    if len(parts) > len(prefix) and tuple(part.lower() for part in parts[: len(prefix)]) == prefix:
        return parts[len(prefix)]
    return ""


def _lever_seed(url: str, _company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host in {"hire.lever.co", "hire.eu.lever.co"}:
        return None
    parts = [part.strip() for part in parsed.path.split("/") if part.strip()]
    if host in {"jobs.lever.co", "jobs.eu.lever.co"}:
        # Lever's postings API matches the board token case-sensitively ("Osmind" answers, "osmind" is "Document
        # not found", session ab-bk1): the URL's case is kept. Seed identity still folds case for dedupe.
        return _normalize_board_identifier(parts[0] if parts else "", preserve_case=True)
    if host in {"api.lever.co", "api.eu.lever.co"}:
        return _normalize_board_identifier(_api_path_board(parts, ("v0", "postings")), preserve_case=True)
    if domain_matches(host, "lever.co"):
        if _is_marketing_vendor_host(host, "lever.co"):
            # Bare apex / www marketing pages (lever.co/customers) are not boards.
            return None
        labels = [label for label in (_host_prefix_labels(host, "lever.co") or []) if label not in GENERIC_LABELS]
        if labels:
            return _normalize_board_identifier(labels[0])
        return _normalize_board_identifier(parts[0].lower() if parts else "")
    return None


def _ashby_seed(url: str, _company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    parts = [part.strip().lower() for part in parsed.path.split("/") if part.strip()]
    if host == "api.ashbyhq.com":
        board = _api_path_board(parts, ("posting-api", "job-board"))
    elif host == "jobs.ashbyhq.com":
        board = parts[0] if parts else ""
    elif domain_matches(host, "ashbyhq.com"):
        if _is_marketing_vendor_host(host, "ashbyhq.com"):
            # Bare apex / www marketing pages (ashbyhq.com/customers) are not boards.
            return None
        labels = [label for label in (_host_prefix_labels(host, "ashbyhq.com") or []) if label not in GENERIC_LABELS]
        if labels:
            return _normalize_board_identifier(labels[0])
        return _normalize_board_identifier(parts[0] if parts else "")
    else:
        return None
    return board.replace(" ", "%20") or None


def _workable_seed(url: str, _company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    parts = [part.strip().lower() for part in parsed.path.split("/") if part.strip()]
    if host == "apply.workable.com" and parts:
        if parts[0] in {"j", "jobs"}:
            return ""
        if parts[0] == "api":
            return _normalize_board_identifier(_api_path_board(parts, ("api", "v1", "widget", "accounts")))
        return _normalize_board_identifier(parts[0])
    return None


def _subdomain_seed(url: str, _company_hint: str, suffix: str) -> str | None:
    host = urlparse(url).netloc.lower()
    prefix_labels = _host_prefix_labels(host, suffix)
    if prefix_labels is None:
        return None
    # Only labels left of the vendor suffix qualify as tenant slugs; the bare
    # apex or www host is the vendor's marketing site, never a board.
    labels = [label for label in prefix_labels if label not in GENERIC_LABELS]
    if not labels:
        return None
    return _normalize_board_identifier(labels[0])


# A Teamtailor tenant outside its default region is served under a short region label ("acme.na.teamtailor.com", A/B
# session ab-bk2): the label stays part of the board so requests reach that host, still on teamtailor.com.
_REGION_LABEL_RE = re.compile(r"[a-z]{2}")


def _teamtailor_seed(url: str, company_hint: str) -> str | None:
    labels = _host_prefix_labels(urlparse(url).netloc.lower(), "teamtailor.com")
    tenant = [label for label in labels or () if label not in GENERIC_LABELS]
    if len(tenant) == 2 and _REGION_LABEL_RE.fullmatch(tenant[1]):
        return _normalize_board_identifier(".".join(tenant))
    return _subdomain_seed(url, company_hint, "teamtailor.com")


def _path_seed(
    url: str, _company_hint: str, *, host_suffix: str, marker: str | None = None, index: int = 0
) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not domain_matches(host, host_suffix):
        return None
    parts = [part.strip().lower() for part in parsed.path.split("/") if part.strip()]
    if marker and marker in parts:
        marker_idx = parts.index(marker)
        if len(parts) > marker_idx + 1:
            return _normalize_board_identifier(parts[marker_idx + 1])
    if len(parts) > index:
        return _normalize_board_identifier(parts[index])
    return None


def _jobvite_seed(url: str, company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    parts = [part.strip().lower() for part in parsed.path.split("/") if part.strip()]
    if host in {"jobs.jobvite.com", "jobs.eu.jobvite.com"}:
        return _normalize_board_identifier(parts[0] if parts else "")
    candidate = _subdomain_seed(url, company_hint, "jobvite.com")
    if candidate:
        return candidate
    if _is_marketing_vendor_host(host, "jobvite.com"):
        # Bare apex / www marketing pages (jobvite.com/customers) are not boards.
        return None
    if parts and parts[0] == "companyjobs":
        # The legacy app path carries an opaque company code (?c=...), not the career-site token.
        return None
    return _normalize_board_identifier(parts[0] if parts else "")


def _factorial_seed(url: str, company_hint: str) -> str | None:
    host = urlparse(url).netloc.lower()
    if domain_matches(host, "jobs.factorialhr.com"):
        return _path_seed(url, company_hint, host_suffix="factorialhr.com", index=0)
    # Careers sites on any Factorial domain: "playtomic.factorial.es" is the board "playtomic".
    for domain in VENDOR_DATA_BY_NAME["factorial"].domains:
        if (candidate := _subdomain_seed(url, company_hint, domain)) is not None:
            return candidate
    return None


def _jazzhr_seed(url: str, company_hint: str) -> str | None:
    candidate = _subdomain_seed(url, company_hint, "applytojob.com")
    if candidate:
        return candidate
    company_slug = _slugify_company(company_hint)
    return _normalize_board_identifier(company_slug)


def _pinpoint_seed(url: str, _company_hint: str) -> str | None:
    candidate = _subdomain_seed(url, "", "pinpointhq.com")
    if candidate:
        return candidate
    return _path_seed(url, "", host_suffix="pinpointhq.com", marker="postings")


def _workday_seed(url: str, _company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not (domain_matches(host, "myworkdayjobs.com") or domain_matches(host, "myworkdaysite.com")):
        return None
    parts = [part.strip() for part in parsed.path.split("/") if part.strip()]
    prefix_limit = 4 if parts and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", parts[0]) else 3
    prefix_parts: list[str] = []
    for part in parts:
        low = part.lower()
        # "job" (classic) and "details" (modern .../details/{slug} URLs) both
        # mark the start of the posting path, after the CXS site segment.
        if low in {"job", "details"}:
            break
        prefix_parts.append(part)
        if len(prefix_parts) >= prefix_limit:
            break
    if not prefix_parts:
        prefix_parts = parts[:2]
    # Shared wdN hosts may serve many recruiting tenants. Dropping the path
    # merges unrelated sites and prevents deterministic CXS verification.
    locator = f"{host}/{'/'.join(prefix_parts)}" if prefix_parts else host
    # Workday CXS site segments are case-sensitive (External != external).
    return _normalize_board_identifier(locator, preserve_case=True)


def _icims_seed(url: str, _company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not domain_matches(host, "icims.com"):
        return None
    return _normalize_board_identifier(host)


def _taleo_seed(url: str, _company_hint: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not domain_matches(host, "taleo.net"):
        return None
    parts = [part.strip() for part in parsed.path.split("/") if part.strip()]
    if "careersection" in [part.lower() for part in parts]:
        idx = [part.lower() for part in parts].index("careersection")
        if len(parts) > idx + 1:
            return _normalize_board_identifier(f"{host}/careersection/{parts[idx + 1]}")
    return _normalize_board_identifier(host)


def _occupop_seed(url: str, _company_hint: str) -> str | None:
    """The share token of an employer's embedded job list (``api.occupop.com/api/jobs-frame/<token>``).

    A posting link (``/shared/job/<ref>``) names no board, so it gives no seed.
    """
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() != OCCUPOP_API_HOST:
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) == 3 and parts[:2] == ["api", "jobs-frame"]:
        return parts[2]
    return None


def _candidatemanager_seed(url: str, _company_hint: str) -> str | None:
    return candidatemanager_board_from_url(url)


# Ashby keeps a real parser module (scoped-search fallback); every other vendor's
# page parser is built from the declarative selector table.
VENDOR_SPECS: tuple[AtsVendorSpec, ...] = (
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["greenhouse"],
        _greenhouse_seed,
    ),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["lever"], _lever_seed),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["ashby"], _ashby_seed),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["workable"],
        _workable_seed,
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["personio"],
        lambda url, hint: _subdomain_seed(url, hint, "personio.de") or _subdomain_seed(url, hint, "personio.com"),
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["recruitee"],
        lambda url, hint: _subdomain_seed(url, hint, "recruitee.com"),
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["teamtailor"],
        _teamtailor_seed,
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["homerun"],
        lambda url, hint: _subdomain_seed(url, hint, "homerun.co"),
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["jobvite"],
        _jobvite_seed,
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["bamboohr"],
        lambda url, hint: _subdomain_seed(url, hint, "bamboohr.com"),
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["breezy"],
        lambda url, hint: _subdomain_seed(url, hint, "breezy.hr"),
    ),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["jazzhr"], _jazzhr_seed),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["factorial"],
        _factorial_seed,
    ),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["pinpoint"],
        _pinpoint_seed,
    ),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["sap_successfactors"], None),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["workday"],
        _workday_seed,
    ),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["icims"], _icims_seed),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["taleo"], _taleo_seed),
    AtsVendorSpec(
        VENDOR_DATA_BY_NAME["hirehive"],
        lambda url, hint: _subdomain_seed(url, hint, "hirehive.com"),
    ),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["occupop"], _occupop_seed),
    AtsVendorSpec(VENDOR_DATA_BY_NAME["candidatemanager"], _candidatemanager_seed),
)

SPEC_BY_NAME = {spec.name: spec for spec in VENDOR_SPECS}


def iter_vendor_specs() -> Iterable[AtsVendorSpec]:
    """Iterate over all registered ATS vendor specifications."""
    return VENDOR_SPECS


def get_vendor_spec(vendor: str | None) -> AtsVendorSpec | None:
    """Look up an ATS vendor specification by name."""
    if not vendor:
        return None
    return SPEC_BY_NAME.get(str(vendor).strip().lower())


def match_vendor_spec_by_domain(domain: str) -> AtsVendorSpec | None:
    """Resolve an ATS vendor specification matching ``domain``."""
    item = match_vendor_by_domain(domain)
    return SPEC_BY_NAME.get(item.name) if item else None


def match_vendor_spec_by_fingerprint(html: str) -> AtsVendorSpec | None:
    """Resolve an ATS vendor specification from HTML fingerprints."""
    item = match_vendor_by_fingerprint(html)
    return SPEC_BY_NAME.get(item.name) if item else None


def infer_vendor_from_host(host: str) -> str | None:
    """Infer the ATS vendor name from a hostname, or return None."""
    item = match_vendor_by_domain(host)
    return item.name if item else None


def parse_ats_page(page: JobRawPage, ats_hints: dict[str, str] | None = None) -> ExtractedJob:
    """Parse a fetched ATS job page into an ``ExtractedJob`` using vendor extractors."""
    parsed_url = urlparse(str(page.final_url or "").strip())
    # Scheme-less URLs ("example.com/jobs") parse with an empty netloc; treat
    # the leading path segment as the host in that case.
    domain = (parsed_url.netloc or parsed_url.path.split("/")[0]).strip().lower()
    parser: ParserFn = parse_generic
    matched = match_vendor_spec_by_domain(domain)
    if matched is None:
        matched = match_vendor_spec_by_fingerprint(page.html)
    if matched is not None:
        parser = matched.parser
    return parser(page, ats_hints=ats_hints)


def extract_seed_from_url(url: str, company_hint: str) -> AtsBoardSeed | None:
    """Extract an ``AtsBoardSeed`` from a candidate board or job URL, or return None."""
    raw_url = str(url or "").strip()
    normalized_url = f"https:{raw_url}" if raw_url.startswith("//") else raw_url
    if "://" not in normalized_url:
        normalized_url = f"https://{normalized_url}"
    try:
        host = admit_url(normalized_url).hostname
    except URLRejected:
        return None
    # Vendor extractors expect the host alone; retain the exact path and query carrying the board token.
    authority = f"[{host}]" if ":" in host else host
    normalized_url = urlparse(normalized_url)._replace(netloc=authority).geturl()
    spec = match_vendor_spec_by_domain(host)
    if spec is not None and spec.name not in _WWW_BOARD_VENDORS and any(
        _is_marketing_vendor_host(host, domain) for domain in spec.domains if domain.count(".") == 1
    ):
        # The vendor's own apex/www site (www.icims.com/products) is marketing,
        # never a tenant board, whatever its path looks like.
        return None

    board_identifier = ""
    if spec and spec.seed_extractor is not None:
        board_identifier = spec.seed_extractor(normalized_url, company_hint) or ""
    elif _greenhouse_seed(normalized_url, company_hint):
        spec = get_vendor_spec("greenhouse")
        board_identifier = _greenhouse_seed(normalized_url, company_hint) or ""

    preserve_case = spec is not None and spec.name in CASE_SENSITIVE_BOARD_VENDORS
    if spec is not None and spec.name == "ashby":
        # Keep a vendor-issued encoded blank as part of the one board path segment.
        if board_identifier in GENERIC_BOARD_IDENTIFIERS or not board_is_valid("ashby", board_identifier):
            return None
    else:
        board_identifier = _normalize_board_identifier(board_identifier, preserve_case=preserve_case)
    if spec is None or not board_identifier:
        return None

    return AtsBoardSeed(
        seed_id=f"api_{spec.name}_{board_identifier}",
        # Opaque tokens (Occupop, CandidateManager) never spell the company's name: keep the hint as given.
        company=(str(company_hint or "").strip()
                 if spec.name in _OPAQUE_BOARD_VENDORS and plausible_company_name(company_hint) else "")
        or _simple_company(company_hint, board_identifier),
        ats=spec.name,
        board_identifier=board_identifier,
        enabled=True,
        priority=200,
        tags=["api-discovered"],
        country_scope="EU",
    )


def board_company_hint(url: str) -> str:
    """A company name spelled from the board slug of an ATS posting URL ("job-boards.greenhouse.io/offerup/..."
    gives "Offerup"), or ``""`` when the board is an opaque token or a host path (Workday) that spells no name."""
    seed = extract_seed_from_url(url, "")
    if seed is None or seed.ats in _OPAQUE_BOARD_VENDORS or any(ch in seed.board_identifier for ch in "./"):
        return ""
    return seed.company


def is_direct_supported_ats_host(host: str) -> bool:
    """Return True if ``host`` matches a registered ATS vendor domain."""
    return match_vendor_by_domain(host) is not None


def supported_ats_probe_vendors() -> tuple[AtsVendorSpec, ...]:
    """Return the ordered subset of ATS vendor specs probed automatically."""
    probeable = (
        "greenhouse",
        "lever",
        "ashby",
        "workable",
        "personio",
        "recruitee",
        "teamtailor",
        "homerun",
        "jobvite",
        "bamboohr",
        "breezy",
        "jazzhr",
        "factorial",
        "pinpoint",
    )
    return tuple(SPEC_BY_NAME[name] for name in probeable)


__all__ = [
    "PROXY_ATS_HOSTS",
    "AtsVendorSpec",
    "canonical_domain_for_vendor",
    "extract_seed_from_url",
    "get_vendor_spec",
    "infer_vendor_from_host",
    "is_direct_supported_ats_host",
    "iter_vendor_specs",
    "match_vendor_spec_by_domain",
    "match_vendor_spec_by_fingerprint",
    "parse_ats_page",
    "supported_ats_probe_vendors",
]
