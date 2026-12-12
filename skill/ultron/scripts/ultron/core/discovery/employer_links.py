"""Bounded same-host vacancy references from an employer page already read during discovery."""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import islice
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ultron.core.discovery.employer_catalog import (
    Reference,
    catalog_job_route,
    catalog_references,
    is_catalog,
    job_references,
)
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.extractors.jsonld import iter_jobposting_nodes, valid_through_expired
from ultron.core.extractors.microdata import directory_items
from ultron.core.extractors.page_title import url_slug_title_line
from ultron.core.extractors.text import collapse_whitespace, is_challenge_text, same_text, visible_job_element
from ultron.core.feeds.urls import feed_link_kind
from ultron.core.job_identity import canonical_job_identity, has_requisition_query
from ultron.infra.urlpolicy import admit_url

EMPLOYER_INDEX = "employer_index"
MAX_PAGE_CHARS = 1_000_000
MAX_LINKS = 300
_MAX_ANCHORS = 1200
_CARD_TAGS = {"li", "tr", "article"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_MAX_URL = 2048
_MAX_TITLE = 200
_DOWNLOAD_ID = re.compile(r"[\w-]{1,128}")
_ID = re.compile(r"[\w.-]{1,128}")
_NON_PAGE = (".pdf", ".doc", ".docx", ".zip", ".jpg", ".png", ".xml", ".json")
_BAD_PATH = frozenset({"login", "logout", "register", "delete", "subscribe", "unsubscribe", "redirect", "apply"})
Opening = tuple[str, str]  # URL, title


def _safe_query(query: str) -> bool:
    # Only a single, explicit requisition key: no tokens, filters, redirects or form actions.
    if not query:
        return True
    pairs = parse_qsl(query, keep_blank_values=True)
    return len(pairs) == 1 and has_requisition_query(query) and bool(_ID.fullmatch(pairs[0][1]))


def _page_host(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port not in {None, 443}:
        return ""
    return admit_url(url, allowed_ports=(443,)).hostname


def is_document_link(url: str) -> bool:
    """Identify employer links that may only be suggested as documents, never fetched as HTML."""
    path = unquote(urlsplit(url).path).lower()
    folder, _, name = path.rpartition("/")
    return path.endswith(".pdf") or (
        folder.endswith("/download") and bool(_DOWNLOAD_ID.fullmatch(name)) and any(c.isdigit() for c in name)
    )


def document_route(url: str) -> bool:
    """Accept a named document, or a suffix-free vacancy route explicitly nominated as a PDF."""
    path = unquote(urlsplit(url).path).lower()
    name = path.rsplit("/", 1)[-1]
    if _BAD_PATH.intersection(path.split("/")):
        return False
    return is_document_link(url) or (bool(_DOWNLOAD_ID.fullmatch(name)) and catalog_job_route(url))


def _target(page: str, host: str, raw: str, *, documents: bool = False) -> str:
    if not raw or len(raw) > _MAX_URL or raw.startswith("#") or not raw.isprintable():
        return ""
    try:
        url = urljoin(page, raw)
        if len(url) > _MAX_URL or _page_host(url) != host:
            return ""
        parsed = urlsplit(url)
        path = unquote(parsed.path).lower()
        if is_document_link(url):
            if not documents or parsed.query or parsed.fragment:
                return ""
        elif path.endswith(_NON_PAGE):
            return ""
        if not path.strip("/") or _BAD_PATH.intersection(path.split("/")):
            return ""
        if any(c in path for c in ("\\", ";", "%", "?", "#")) or not path.isprintable():
            return ""
        normalized = normalize_url(url)
        if not _safe_query(urlsplit(normalized).query) or feed_link_kind(normalized) == "company_page":
            return ""
        # A redirect is never followed for an automatic detail. Preserve the advertised slash.
        return urlsplit(normalized)._replace(path=urlsplit(url).path).geturl()
    except ValueError:
        return ""


def _individual_route(url: str, title: str) -> bool:
    parsed = urlsplit(url)
    last = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1])
    if parsed.query or url_slug_title_line(url, [title]):
        return True
    slug = re.findall(r"\w+", last.replace("_", " ").casefold())
    if len(slug) >= 2 and len(last) >= 12 and re.findall(r"\w+", title.casefold())[:len(slug)] == slug:
        return True
    return catalog_job_route(url) and bool(_ID.fullmatch(last)) and any(ch.isdigit() for ch in last)


def _anchor_titles(anchor: Tag) -> Iterator[str]:
    if any(rel.casefold() == "nofollow" for rel in anchor.get("rel", [])):
        return
    if not visible_job_element(anchor):
        return
    yield anchor.get_text(" ", strip=True)
    # A single-action vacancy card can put the role in a heading and use a generic link caption.
    card = anchor.find_parent(_CARD_TAGS)
    if card is None:
        return
    if len(card.find_all("a", href=True, limit=2)) != 1:
        return
    headings = card.find_all(_HEADING_TAGS, limit=2)
    if len(headings) == 1 and visible_job_element(headings[0]):
        yield headings[0].get_text(" ", strip=True)


def _directory_cards(
    soup: BeautifulSoup, base: str, host: str, document_nodes: list[dict],
) -> tuple[list[dict], set[str]]:
    cards: dict[str, dict] = {}
    rejected: set[str] = set()
    items = list(directory_items(soup, MAX_LINKS))
    for index, job in enumerate([*items, *document_nodes]):
        raw, title = job.get("url"), job.get("title")
        if not isinstance(raw, str) or not (url := _target(base, host, raw, documents=True)):
            continue
        # A document needs a visible link. Embedded evidence may disqualify one but never supplies a link.
        if index >= len(items) and not is_document_link(url):
            continue
        if not isinstance(title, str) or valid_through_expired(job.get("validThrough")) or (
            url in cards and not same_text(cards[url]["title"], title)
        ):
            rejected.add(url)
        else:
            cards[url] = job
    return [card for url, card in cards.items() if url not in rejected and not is_document_link(url)], rejected


def _references(soup: BeautifulSoup, base: str, host: str, *, documents: bool) -> Iterator[Reference]:
    embedded = list(islice(iter_jobposting_nodes(soup), MAX_LINKS))
    cards, rejected = _directory_cards(soup, base, host, embedded if documents else [])
    for anchor in soup.find_all("a", href=True, limit=_MAX_ANCHORS):
        href = str(anchor["href"]).strip()
        if rejected or anchor.has_attr("download"):
            target = _target(base, host, href, documents=documents)
            if target in rejected or (anchor.has_attr("download") and not is_document_link(target)):
                continue
        for title in _anchor_titles(anchor):
            yield href, title, False
    yield from job_references(embedded, MAX_LINKS)
    yield from job_references(cards, MAX_LINKS)


def _base_url(page: str, host: str, soup: BeautifulSoup) -> str:
    base = soup.find("base", href=True)
    if not base:
        return page
    try:
        resolved = urljoin(page, str(base["href"]))
        if len(resolved) <= _MAX_URL and _page_host(resolved) == host:
            return resolved
    except ValueError:
        return ""
    return ""


def _skip_page(soup: BeautifulSoup) -> bool:
    if is_challenge_text(soup.get_text(" ", strip=True)):
        return True
    return any(
        {"nofollow", "none"}.intersection(str(meta.get("content", "")).casefold().replace(",", " ").split())
        for meta in soup.find_all("meta") if str(meta.get("name", "")).casefold() == "robots"
    )


def employer_openings(page: str, html: str, *, include_documents: bool = False) -> tuple[Opening, ...]:
    """Collect distinct vacancy link and title pairs without visiting them or treating them as postings."""
    try:
        host = _page_host(page)
    except ValueError:
        return ()
    if not host or not urlsplit(page).path.strip("/") or not html or len(html) > MAX_PAGE_CHARS:
        return ()
    if is_catalog(page, html):
        include_documents = False
        base, references = page, catalog_references(html, MAX_LINKS)
    else:
        soup = BeautifulSoup(html, "html.parser")
        base = _base_url(page, host, soup)
        if not base or _skip_page(soup):
            return ()
        references = _references(soup, base, host, documents=include_documents)
    current = canonical_job_identity(page).identity_key
    seen: set[tuple[str, str]] = set()
    openings = []
    for raw, text, structured in islice(references, MAX_LINKS):
        title = collapse_whitespace(text)
        if not title or len(title) > _MAX_TITLE or not title.isprintable():
            continue
        url = _target(base, host, raw.strip(), documents=include_documents and not structured)
        if not url or not (structured or is_document_link(url) or _individual_route(url, title)):
            continue
        identity = canonical_job_identity(url).identity_key
        # A generic caption may precede the matching heading or JobPosting for the same URL.
        if identity != current and (identity, title) not in seen:
            seen.add((identity, title))
            openings.append((url, title))
    return tuple(openings)
