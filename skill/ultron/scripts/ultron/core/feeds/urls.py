"""URL extraction and redirect-unwrapping helpers for public job feeds."""

from __future__ import annotations

import re
from collections.abc import Callable
from html import unescape
from urllib.parse import ParseResult, parse_qs, unquote, urlparse

from bs4 import BeautifulSoup

from ultron.core.ats.clients.base import AtsHTTPClient
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.ats.vendors import domain_matches
from ultron.core.job_identity import canonical_job_identity
from ultron.infra.http_errors import HostBlocked, RequestBudgetExceeded

URL_RE = r"https?://[^\s\"'<>]+"
_JSON_URL_DELIMITER_RE = re.compile(r"\\u00(26|2f|3d|3f)", re.IGNORECASE)
AGGREGATOR_DOMAINS = {
    "arbeitnow.com",
    "www.arbeitnow.com",
    "remotive.com",
    "www.remotive.com",
    "remoteok.com",
    "www.remoteok.com",
    "themuse.com",
    "www.themuse.com",
    "weworkremotely.com",
    "www.weworkremotely.com",
    "jobicy.com",
    "www.jobicy.com",
    "remoteineurope.com",
    "www.remoteineurope.com",
    "euroremotejobs.com",
    "www.euroremotejobs.com",
    "remote.co",
    "www.remote.co",
    "himalayas.app",
    "www.himalayas.app",
    "workingnomads.com",
    "www.workingnomads.com",
    "remotifyeurope.com",
    "www.remotifyeurope.com",
    # Job boards and listing sites whose pages copy employers' postings (seen in agent searches).
    "web3.career",
    "www.web3.career",
    "startup.jobs",
    "www.startup.jobs",
    "shecodes.io",
    "www.shecodes.io",
    "cvmarket.lt",
    "www.cvmarket.lt",
    "djinni.co",
    "www.djinni.co",
    "freehire.me",
    "www.freehire.me",
    "dreamworkhq.com",  # session ab-fs2: reposts employers' postings ("View original posting")
    "www.dreamworkhq.com",
    "join.com",
    "www.join.com",
    "globalremotely.com",
    "www.globalremotely.com",
    "remotefirstjobs.com",
    "www.remotefirstjobs.com",
    "jooble.org",
    "www.jooble.org",
    "wellfound.com",
    "www.wellfound.com",
    "builtin.com",
    "www.builtin.com",
    "remoterocketship.com",
    "www.remoterocketship.com",
    "arc.dev",
    "www.arc.dev",
    "jobgether.com",
    "www.jobgether.com",
    "seedtable.com",
    "www.seedtable.com",
    "remotefront.com",
    "www.remotefront.com",
    "dynamitejobs.com",
    "www.dynamitejobs.com",
    "nodesk.co",
    "www.nodesk.co",
    "euremotejobs.com",
    "www.euremotejobs.com",
    "agenticjobs.com",
    "www.agenticjobs.com",
    "hiring.lat",
    "www.hiring.lat",
    "infojobs.net",
    "www.infojobs.net",
    # Venture-capital portfolio job boards (jobs.<fund>.com, mostly on Getro): copies of portfolio postings.
    "getro.com",
    "jobs.generalcatalyst.com",
    "jobs.a16z.com",
    "jobs.sequoiacap.com",
    "jobs.indexventures.com",
    "jobs.lsvp.com",
    "jobs.accel.com",
    "jobs.balderton.com",
    "jobs.northzone.com",
    "jobs.creandum.com",
    "jobs.atomico.com",
    "jobs.eqtventures.com",
    # Adzuna, the keyed role source of ``ultron search``: its links are listing pages (adzuna.es, adzuna.co.uk, ...).
    "adzuna.com",
    "www.adzuna.com",
    # Job boards whose pages list other employers' postings.
    "reed.co.uk",
    "www.reed.co.uk",
    # Job boards and listing sites that web searches return; their pages copy or list other employers' postings.
    "dailyremote.com",
    "remotestack.in",
    "remotelyaijobs.com",
    "glassdoor.com",
    # A four-day-week job board whose pages copy employers' postings (session ab-fin3: PVcase).
    "4dayweek.io",
    "www.4dayweek.io",
    # Job boards whose pages list or copy employers' postings (session ab-fin6: web finds rescued or kept).
    "virtualvocations.com",
    "www.virtualvocations.com",
    "eu-startups.com",
    "www.eu-startups.com",
    "jobera.com",
    "www.jobera.com",
    "nomado24.com",
    "nomado24.de",
    "www.nomado24.de",
    # Public and multi-employer job boards whose pages list other employers' postings (A/B session rn1: web finds
    # fetched and dropped, one answering 403 and then host_blocked). Exact hosts only, never their parent domains.
    "findajob.dwp.gov.uk",
    "jobs.service.gov.uk",
    "www.jobs.service.gov.uk",
    "carehome.co.uk",
    "www.carehome.co.uk",
}
SHORTENER_DOMAINS = {
    "amz.run",
    "bit.ly",
    "t.co",
    "tinyurl.com",
    "buff.ly",
    "lnkd.in",
}


_EMPLOYER_JOB_PATH = re.compile(
    r"/(?:jobs?|careers?|positions?|vacanc(?:y|ies)|openings?|apply|join-us|oferta-de-empleo)/[^/?#]{3}"
)


def has_employer_job_path(url: str) -> bool:
    """Recognize an individual opening route with a job identifier or slug."""
    return bool(_EMPLOYER_JOB_PATH.search(urlparse(url).path.lower()))


def looks_like_company_jobs_url(url: str) -> bool:
    """Return True if ``url`` appears to point to a company careers or job page."""
    parsed = urlparse(url)
    path = parsed.path.lower()
    host = parsed.netloc.lower()
    if host in AGGREGATOR_DOMAINS or host in SHORTENER_DOMAINS:
        return False
    tokens = ("career", "careers", "job", "jobs", "hiring", "work-with-us")
    if any(token in path for token in tokens):
        return True
    return any(token in host for token in ("careers.", ".careers", "jobs.", ".jobs"))


def iter_string_values(obj) -> list[str]:
    """Collect all string values recursively from nested mappings and lists."""
    values: list[str] = []
    stack = [obj]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            stack.extend(current.values())
            continue
        if isinstance(current, list):
            stack.extend(current)
            continue
        if isinstance(current, str):
            values.append(current)
    return values


def extract_urls_from_text(text: str) -> list[str]:
    """Find HTTP(S) URLs inside raw or HTML-escaped text."""
    normalized = _decode_url_delimiters(unescape(text))
    return [_strip_link_punctuation(url) for url in re.findall(URL_RE, normalized)]


def _decode_url_delimiters(text: str) -> str:
    return _JSON_URL_DELIMITER_RE.sub(lambda match: chr(int(match[1], 16)), text.replace("\\/", "/"))


def _strip_link_punctuation(value: str) -> str:
    link = value.strip().rstrip(".,")
    if link.endswith(")"):
        trailing = len(link) - len(link.rstrip(")"))
        unmatched = min(trailing, link.count(")") - link.count("("))
        if unmatched > 0:
            link = link[:-unmatched]
    return link


def parse_feed_url(url: str) -> ParseResult | None:
    """Parse an HTTP(S) feed link with a usable authority."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    return parsed if parsed.scheme in {"http", "https"} and parsed.hostname else None


def redirect_targets(url: str) -> list[str]:
    """Extract destination URLs from known redirect query parameters."""
    parsed = parse_feed_url(url)
    if parsed is None:
        return []
    params = parse_qs(parsed.query)
    keys = (
        "url",
        "u",
        "target",
        "redirect",
        "redirect_url",
        "destination",
        "dest",
        "job_url",
        "apply_url",
        "link",
    )
    out: list[str] = []
    for key in keys:
        for val in params.get(key, []):
            clean = val.strip()
            if not clean.startswith(("http://", "https://")):
                clean = unquote(clean)
            if parse_feed_url(clean) is not None:
                out.append(clean)
    return out


def candidate_urls_from_row(row: dict, *, on_invalid: Callable[[], None] | None = None) -> list[str]:
    """Extract candidate URLs and optionally report rejected links."""
    urls: list[str] = []
    explicit_keys = (
        "url",
        "job_url",
        "apply_url",
        "application_url",
        "apply_link",
        "source_url",
        "external_url",
        "redirect_url",
    )
    for key in explicit_keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            urls.append(value.strip())

    for text in iter_string_values(row):
        if "http" not in text:
            continue
        urls.extend(extract_urls_from_text(text))

    expanded: list[str] = []
    seen: set[str] = set()
    for item in urls:
        clean = _strip_link_punctuation(_decode_url_delimiters(item))
        if clean in seen or not clean.startswith(("http://", "https://")):
            continue
        seen.add(clean)
        if parse_feed_url(clean) is None:
            if on_invalid is not None:
                on_invalid()
            continue
        expanded.append(clean)
        for target in redirect_targets(clean):
            if target not in seen:
                seen.add(target)
                expanded.append(target)
    return expanded


class PageLinksUnavailable(Exception):
    """Page links could not be checked."""


def fetch_page_links(
    url: str, timeout: int, *, client: AtsHTTPClient, require_completed: bool = False, literal_only: bool = False,
) -> list[str]:
    """Links found on ``url``. ``client`` is required (ULTRON has a single network path).

    ``HttpClient.get_text`` returns ``(status, final_url, text)``; it carries no headers, so the
    HTML check relies on the body only. The network failures MARK III swallowed (any ``Exception``)
    are swallowed here too, except the request budget and a blocked host or vendor (nothing was requested, so
    the page is unchecked, not empty), which propagate. With ``require_completed``, a failed
    fetch raises ``PageLinksUnavailable`` instead of returning an empty list. With ``literal_only``, return
    only visited URLs and literal anchor or iframe targets, excluding redirect parameters and text.
    """
    try:
        status, final_url, text = client.get_text(url)  # type: ignore[attr-defined]
    except (RequestBudgetExceeded, HostBlocked):
        raise
    except Exception as exc:
        if require_completed:
            raise PageLinksUnavailable from exc
        return []
    if status >= 400:
        if require_completed:
            raise PageLinksUnavailable
        return []

    out: list[str] = []
    seen: set[str] = set()

    def add(link: str) -> None:
        clean = _strip_link_punctuation(link)
        if not clean or clean in seen:
            return
        if parse_feed_url(clean) is not None:
            seen.add(clean)
            out.append(clean)
            for target in (() if literal_only else redirect_targets(clean)):
                if target not in seen:
                    seen.add(target)
                    out.append(target)

    add(url)
    add(final_url)

    text = text or ""
    if "<html" not in text.lower() and "<a " not in text.lower():
        return out

    try:
        soup = BeautifulSoup(text, "html.parser")
        for node in soup.select("a[href], iframe[src]"):
            href = str(node.get("href" if node.name == "a" else "src", "")).strip()
            if href.startswith("http://") or href.startswith("https://"):
                add(href)
        if literal_only:
            return out[:300]
        for node in soup.select("meta[content]"):
            content = str(node.get("content", ""))
            for extracted in extract_urls_from_text(content):
                add(extracted)
    except Exception:
        # Malformed markup only skips the HTML pass; the plain-text URL scan below still runs.
        pass

    if literal_only:
        return out[:300]
    for extracted in extract_urls_from_text(text[:180000]):
        add(extracted)
    return out[:300]


# Second-level labels under a country domain (``arbeitnow.co.uk``, ``foo.com.au``).
COUNTRY_SLDS = frozenset({"co", "com", "org", "net"})
_AGGREGATORS = {d.removeprefix("www.") for d in AGGREGATOR_DOMAINS}
# Names too generic to match across TLDs (``remote.co`` must not claim ``remote.de`` or ``remote.acme.de``).
_ORDINARY_WORD_NAMES = frozenset({"arc", "join", "jobs", "hiring", "startup"})
_AGGREGATOR_NAMES = {d.split(".")[0] for d in _AGGREGATORS} - {"remote"}
_CROSS_TLD_AGGREGATOR_NAMES = _AGGREGATOR_NAMES - _ORDINARY_WORD_NAMES - {"reed", "web3", "builtin"}


def is_aggregator_host(host: str) -> bool:
    """``host`` (a hostname or netloc) belongs to a job aggregator of ``AGGREGATOR_DOMAINS``.

    Also matches subdomains and the same site under another country domain (``www.arbeitnow.co.uk``
    for ``arbeitnow.com``): ``<name>.<tld>`` or ``<name>.<co|com|org|net>.<tld>`` whose name is a
    non-generic aggregator name. Hosts on a supported ATS domain are never aggregators.
    """
    h = str(host or "").lower().rpartition("@")[2]
    h = h.rsplit(":", 1)[0] if h.count(":") == 1 else h  # drop the port (IPv6 literals are not aggregators)
    h = h.rstrip(".").removeprefix("www.")
    if not h or is_direct_supported_ats_host(h):
        return False
    if h in _AGGREGATORS or any(h.endswith("." + d) for d in _AGGREGATORS):
        return True
    name, _, rest = h.partition(".")
    if not rest or name not in _CROSS_TLD_AGGREGATOR_NAMES:
        return False
    labels = rest.split(".")
    return len(labels) == 1 or (len(labels) == 2 and labels[0] in COUNTRY_SLDS)


# ATS boards an intermediary runs under its own name to re-post other employers' jobs, hiding the employer
# (``(vendor, board)``). An aggregator's own name is not enough: Glassdoor or Wellfound hire on boards of their own.
INTERMEDIARY_ATS_BOARDS = frozenset({("lever", "jobgether")})  # session ab-fin3 x1: four 404 copies, one proposal


def is_aggregator_board(url: str) -> bool:
    """Whether ``url`` is a posting on one of the ``INTERMEDIARY_ATS_BOARDS``: an aggregator copy, not the employer's."""
    seed = extract_seed_from_url(url, "")
    return seed is not None and (seed.ats, str(seed.board_identifier).casefold()) in INTERMEDIARY_ATS_BOARDS


_INTERMEDIARY_NAMES = frozenset(board for _vendor, board in INTERMEDIARY_ATS_BOARDS)
# Aggregator names that are ordinary words an employer may also be called ("Arc", "Join"): never read as a name.
_NAME_NOISE_RE = re.compile(r"[^a-z0-9-]")


def is_aggregator_name(name: str) -> bool:
    """Whether ``name`` is the whole name of an aggregator or of an intermediary board ("Jobgether", "We Work
    Remotely", "jobgether.com"), read case- and space-blind; generic names ("Remote", "Arc") never count.

    Such a name on an aggregator hit is the reseller's, not the employer's: it is no employer lead.
    """
    low = str(name or "").strip().casefold()
    if "." in low and " " not in low:
        low = low.split(".", 1)[0]  # a bare domain ("jobgether.com")
    key = _NAME_NOISE_RE.sub("", low)
    return (key in _AGGREGATOR_NAMES and key not in _ORDINARY_WORD_NAMES) or key in _INTERMEDIARY_NAMES


# Path segments of a company's careers index ("/careers", "/company/careers", "/en/jobs"), never of a posting.
_LANDING_SEGMENTS = frozenset({
    "about", "career", "careers", "company", "hiring", "job", "jobs", "join", "join-us", "joinus", "openings",
    "open-positions", "team", "vacancies", "work-with-us",
})
_LOCALE_SEGMENT_RE = re.compile(r"[a-z]{2}(?:[-_][a-z]{2})?")
# ATS hosts whose first path segment is the board (a posting always adds more segments).
_PATH_BOARD_HOSTS = frozenset({
    "apply.workable.com", "boards.greenhouse.io", "job-boards.greenhouse.io",
    "jobs.ashbyhq.com", "jobs.eu.jobvite.com", "jobs.eu.lever.co", "jobs.jobvite.com", "jobs.lever.co",
})


def feed_link_kind(url: str) -> str:
    """``posting``, ``board_root`` (a whole ATS board), ``company_page`` (home page or careers index) or ``unknown``.

    Only ``posting`` and ``unknown`` links are fetched as postings. A posting has a vendor job identity
    (``canonical_job_identity``); a board root is an ATS URL with no path, only the board segment, only a
    careers index word, or a Workable company page; a company page is a bare host or a path made only of careers words and locales.
    """
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        return "unknown"
    if not canonical_job_identity(url).identity_key.startswith("url:"):
        return "posting"
    segments = [segment.lower() for segment in parsed.path.split("/") if segment]
    if is_direct_supported_ats_host(host):
        if not segments or (domain_matches(host, "workable.com") and segments[0] == "company"):
            return "board_root"
        # A Workday site without a /job/ or /details/ segment is its search page
        # ("<tenant>.wd3.myworkdayjobs.com/pt-BR/Careers"); a posting has one (".../External/details/1").
        if domain_matches(host, "myworkdayjobs.com") or domain_matches(host, "myworkdaysite.com"):
            return "unknown" if {"job", "details"} & set(segments) else "board_root"
        # One segment is the board on path-style hosts (jobs.lever.co/<board>); on tenant subdomains it may be
        # a posting slug (Homerun), so only a careers index word ("/careers", "/jobs") counts there.
        if len(segments) == 1 and (host in _PATH_BOARD_HOSTS or segments[0] in _LANDING_SEGMENTS):
            return "board_root"
        return "unknown"
    if parsed.query:
        return "unknown"
    if all(segment in _LANDING_SEGMENTS or _LOCALE_SEGMENT_RE.fullmatch(segment) for segment in segments):
        return "company_page"
    return "unknown"
