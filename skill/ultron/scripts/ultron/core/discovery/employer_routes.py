"""Evidence for a possible first-party vacancy outside familiar recruitment paths."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlsplit

from ultron.core.discovery.localization_data import APPLICATION_ACTIONS, VACANCY_PATH_SEGMENTS
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.extractors.base import APPLY_HINT_TERMS
from ultron.core.extractors.page_title import strip_page_title_suffix
from ultron.core.job_identity import has_requisition_query
from ultron.core.models import ExtractedJob
from ultron.core.rules.term_matching import normalize_text
from ultron.core.web_search.models import SearchHit

# These checks guide inspection only. A fetched posting must corroborate the title before delivery.
_IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{3,100}")
_REFERENCE = re.compile(r"[a-z]{0,8}[0-9]{3,20}[a-z0-9]{0,8}")
_SHORT_REFERENCE = re.compile(r"[a-z]{2,10}[-_][0-9]{2,12}")
_COMPOUND_REFERENCE = re.compile(r"[0-9]{3,12}[-_][a-z][a-z0-9]{0,12}[0-9]")
_MARKER = re.compile(r"\b[mfwdhx](?:[-/][mfwdhx]){1,3}\b", re.IGNORECASE)
_SKIP_SEGMENTS = frozenset({
    "about", "about-us", "academy", "author", "authors", "blog", "category", "conference", "contact",
    "course", "courses", "directory", "download", "education", "event", "events", "faq", "forum", "guide", "guides",
    "insights", "interview", "job-fair", "job-fairs", "legal", "logout", "members", "media", "newsletter",
    "our-people", "our-team", "people", "policies", "portfolio", "profile", "profiles", "resources",
    "salaries", "salary", "services", "staff", "subscribe", "tag", "tags", "team", "training",
})
_APPLY = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(normalize_text(s)) for s in (*APPLY_HINT_TERMS, *APPLICATION_ACTIONS) if " " in s)
    + r")(?!\w)"
)
_NON_DETAIL = (".doc", ".docx", ".json", ".pdf", ".png", ".rss", ".xml", ".zip")


def requisition_detail(url: str) -> bool:
    """Recognize one explicit requisition key, including on an employer's site root."""
    parts = urlsplit(normalize_url(url))
    if not _public_route(parts.hostname or "") or parts.scheme != "https" or parts.port not in {None, 443}:
        return False
    query = parts.query
    pairs = parse_qsl(query, keep_blank_values=True)
    if len(pairs) != 1:
        return False
    key, value = pairs[0]
    if key.casefold() in {"rid", "wdi"}:
        return False  # ambiguous without any other signal on a non-ATS site
    explicit = has_requisition_query(query) or key.casefold() in {"ashby_jid", "postingid"}
    return explicit and bool(_IDENTIFIER.fullmatch(value)) and any(c.isdigit() for c in value)


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[^\W_]+", normalize_text(text)) if len(word) >= 3 and word.isalpha()}


def _overlap(words: set[str], text: str) -> bool:
    common = words & _words(text)
    return len(common) >= 2 or any(len(word) >= 9 for word in common)


def _public_route(host: str) -> bool:
    # Admission and the subsequent request still go through the public URL and DNS policies.
    host = host.rstrip(".")
    return "." in host and not host.endswith((".local", ".internal", ".localhost", ".home.arpa"))


def _reference(piece: str) -> bool:
    if piece.isdecimal() and len(piece) == 4 and 1900 <= int(piece) <= 2100:
        return False
    return bool(_REFERENCE.fullmatch(piece))


def _opening_text(hit: SearchHit) -> bool:
    text = normalize_text(hit.title + " " + hit.snippet)
    return bool(_MARKER.search(text) or _APPLY.search(text))


def _code(leaf: str) -> bool:
    # Search terms and a plain number also describe articles, courses and staff directories.
    return bool(_SHORT_REFERENCE.fullmatch(leaf) or _COMPOUND_REFERENCE.fullmatch(leaf)) or (
        any(c.isalpha() for c in leaf) and _reference(leaf)
    )


def _role_route(hit: SearchHit, parts: list[str]) -> bool:
    words = _words(hit.title)
    if not words:
        return False
    leaf = parts[-1]
    pieces = re.findall(r"[a-z0-9]+", leaf)
    reference = any(_reference(piece) for piece in pieces) or bool(_SHORT_REFERENCE.fullmatch(leaf))
    vacancy = any(s in VACANCY_PATH_SEGMENTS for s in parts[:-1])
    if reference and vacancy:
        return True
    if reference and _overlap(words, hit.query[:600]) and (_code(leaf) or _opening_text(hit)):
        return True
    # A final bare identifier can follow a segment spelling the advertised title.
    name = parts[-2] if len(parts) > 1 and _reference(leaf) else leaf
    if not _overlap(words, name):
        return False
    return vacancy or reference or _opening_text(hit)


def possible_employer_detail(hit: SearchHit) -> bool:
    """Check corroborating signals on an otherwise unrecognized, already permitted employer result."""
    parsed = urlsplit(hit.url)
    if parsed.scheme != "https" or parsed.port not in {None, 443} or parsed.fragment or not hit.title.strip():
        return False
    if not _public_route(parsed.hostname or "") or len(hit.url) > 2048:
        return False
    path = unquote(parsed.path).casefold()
    parts = path.strip("/").split("/")
    if _SKIP_SEGMENTS.intersection(parts) or path.endswith(_NON_DETAIL):
        return False
    if parsed.query:
        return requisition_detail(hit.url)
    return bool(path.strip("/")) and _role_route(hit, parts)


def _title_words(title: str, employer: str, domain: str) -> list[str]:
    names = (employer, *domain.split(".")[:-1])
    clean = strip_page_title_suffix(title, anchors=(), site_names=names)
    return re.findall(r"[^\W_]+[+#]*", normalize_text(_MARKER.sub(" ", clean)))


def confirms_employer_detail(job: ExtractedJob, expected_title: str) -> bool:
    """Require independent posting evidence and agreement with the search title on a tentative hit."""
    expected = _title_words(expected_title, job.company, job.domain)
    if not expected or expected != _title_words(job.title, job.company, job.domain):
        return False
    return job._field_provenance.get("title") in {"jsonld", "microdata"} or bool(_APPLY.search(normalize_text(job.body_text)))
