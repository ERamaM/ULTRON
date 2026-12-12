"""Read links from a single employer-published vacancy catalogue, without following other indexes."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from itertools import islice
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as ET

from ultron.core.discovery.localization_data import VACANCY_PATH_SEGMENTS
from ultron.core.extractors.jsonld import jobposting_nodes, valid_through_expired
from ultron.core.feeds.urls import has_employer_job_path
from ultron.core.json_walk import load_json_or_none

# A structured JobPosting identifies its own detail. A feed item must also have a posting-shaped route.
Reference = tuple[str, str, bool]
_ATOM = "{http://www.w3.org/2005/Atom}"
_MAP = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_DATA_EXTENSIONS = (".rss", ".atom", ".xml", ".json", ".jsonld")
_FEED_ROOT = re.compile(r"<(?:[\w.-]{1,120}:)?(?:rss|feed|urlset|sitemapindex)(?:\s|/?>)", re.IGNORECASE)
_XML_DOCTYPE = re.compile(r"<!doctype\s+(?=\S)(?!html(?:\s|>))", re.IGNORECASE)
_JSON_ROOT = re.compile(r'(?:\{\s*["}]|\[\s*[\[{\]"])')
_PREAMBLE = re.compile(r"[\s\ufeff]*")
_REQUISITION = re.compile(r"[A-Za-z]{0,8}[-_]?[0-9]{2,20}")
_JOB_TYPES = frozenset({"jobposting", "https://schema.org/jobposting", "http://schema.org/jobposting"})
_NON_JOB = frozenset({"blog", "news", "legal", "articles", "press", "privacy", "privacy-policy", "newsletter"})


def is_catalog(page: str, text: str) -> bool:
    """Identify non-HTML inputs before scanning for board links, even for an invalid data file."""
    if urlsplit(page).path.lower().endswith(_DATA_EXTENSIONS):
        return True
    # Inspect the root, never content quoted in a comment or an HTML script. Skip XML declarations and PIs.
    position = 0
    for _ in range(64):
        position = _PREAMBLE.match(text, position).end()
        if text.startswith("<!--", position):
            marker = "-->"
        elif text.startswith("<?", position):
            marker = "?>"
        else:
            return any(pattern.match(text, position) for pattern in (_FEED_ROOT, _JSON_ROOT, _XML_DOCTYPE))
        end = text.find(marker, position + 2)
        if end < 0:
            return True
        position = end + len(marker)
    return True


def catalog_job_route(url: str) -> bool:
    """Require a vacancy route for an unstructured entry, including local-language job paths."""
    segments = unquote(urlsplit(url).path).lower().strip("/").split("/")
    return not _NON_JOB.intersection(segments) and (
        has_employer_job_path(url) or any(s in VACANCY_PATH_SEGMENTS for s in segments[:-1])
    )


def _schema_posting(node: dict) -> bool:
    value = node.get("@type")
    types = value if isinstance(value, list) else (value,)
    return any(isinstance(t, str) and t.strip().casefold() in _JOB_TYPES for t in types)


def _editorial_link(url: str) -> bool:
    try:
        return bool(_NON_JOB.intersection(unquote(urlsplit(url).path).lower().split("/")))
    except ValueError:
        return True


def job_references(nodes: Iterable[dict], limit: int) -> Iterator[Reference]:
    """Take a bounded set of non-expired JobPosting links from embedded or standalone data."""
    for node in islice(nodes, limit):
        url, title = node.get("url"), node.get("title")
        if not isinstance(url, str) or not isinstance(title, str) or not _schema_posting(node):
            continue
        if not _editorial_link(url) and not valid_through_expired(node.get("validThrough")):
            yield url, title, True


def _single_text(parent: Element, field: str) -> str:
    fields = parent.findall(field)
    if len(fields) != 1 or len(fields[0]):
        return ""
    return (fields[0].text or "").strip()


def _atom_link(entry: Element) -> str:
    links = [node.get("href", "").strip() for node in entry.iterfind(_ATOM + "link")
             if node.get("rel", "alternate").strip().casefold() in {"", "alternate"}]
    return links[0] if len(links) == 1 else ""


def _route_hint(url: str) -> str:
    # A sitemap has no role field. Require a job route, never general company pages with topical slugs.
    if not catalog_job_route(url):
        return ""
    parsed = urlsplit(url)
    parent, _, slug = parsed.path.rstrip("/").rpartition("/")
    if _REQUISITION.fullmatch(slug):
        if not catalog_job_route(parsed._replace(path=parent).geturl()):
            return ""
        slug = parent.rsplit("/", 1)[-1]
    if unquote(slug).casefold() in VACANCY_PATH_SEGMENTS:
        return ""
    words = unquote(slug).replace("-", " ").replace("_", " ").split()
    if sum(word.isalpha() for word in words) < 2:
        return ""
    return " ".join(words)


def _xml_entries(root: Element, limit: int) -> Iterator[tuple[str, str]]:
    # Ordinary feed collectors can use a guid or the first of several links. Automatic employer details
    # require one unambiguous link on the item itself, with no HTML discovery in descriptions or enclosures.
    if root.tag == "rss":
        for item in islice(root.iterfind("channel/item"), limit):
            yield _single_text(item, "link"), _single_text(item, "title")
    elif root.tag == _ATOM + "feed":
        for entry in islice(root.iterfind(_ATOM + "entry"), limit):
            yield _atom_link(entry), _single_text(entry, _ATOM + "title")
    elif root.tag == _MAP + "urlset":
        for row in islice(root.iterfind(_MAP + "url"), limit):
            url = _single_text(row, _MAP + "loc")
            try:
                yield url, _route_hint(url)
            except ValueError:
                continue


def catalog_references(text: str, limit: int) -> Iterator[Reference]:
    """Read only absolute detail links, ignoring XML bases, guessed URLs, nested sitemaps and descriptions."""
    raw = text.lstrip("\ufeff \t\n\r")
    if raw.startswith(("{", "[")):
        for url, title, structured in job_references(jobposting_nodes(load_json_or_none(raw)), limit):
            if url.startswith("https://"):
                yield url, title, structured
        return
    try:
        root = ET.fromstring(raw, forbid_dtd=True)
    except (ET.ParseError, ValueError, LookupError):
        return
    for url, title in _xml_entries(root, limit):
        if not url.startswith("https://") or not title:
            continue
        try:
            if catalog_job_route(url):
                yield url, title, False
        except ValueError:
            continue
