"""Bounded schema.org JobPosting Microdata for employer directories and individual job pages."""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from ultron.core.extractors.text import hidden_job_element, same_text, visible_job_element

_JOB_TYPES = frozenset({"https://schema.org/jobposting", "http://schema.org/jobposting"})
_LINK_FIELDS = frozenset({"title", "url", "validThrough"})
_JOB_FIELDS = _LINK_FIELDS | {
    "datePosted", "dateModified", "description", "identifier", "hiringOrganization",
    "jobLocation", "jobLocationType", "applicantLocationRequirements",
}
_PLACES = frozenset({"name", "address", "addressLocality", "addressRegion", "addressCountry", "streetAddress"})
_CHILDREN = {
    "identifier": frozenset({"value"}),
    "hiringOrganization": frozenset({"name"}),
    "jobLocation": _PLACES,
    "applicantLocationRequirements": _PLACES,
    "address": _PLACES - {"address"},
    "addressCountry": frozenset({"name"}),
}
_REPEATED = frozenset({"jobLocation", "applicantLocationRequirements", "address"})
_MAX_PROPERTIES = 100
_MAX_DEPTH = 32
_MAX_VALUE = 2048
_MAX_DESCRIPTION = 120000


class _InvalidItem(ValueError):
    """The item cannot be decoded unambiguously within the supported subset."""


def _job_type(value: str | None) -> bool:
    return bool(value and _JOB_TYPES.intersection(value.casefold().split()))


def _scopes(soup: BeautifulSoup, limit: int) -> list[Tag]:
    return soup.find_all(attrs={"itemscope": True, "itemtype": _job_type}, limit=limit)


def has_jobposting(soup: BeautifulSoup) -> bool:
    """Distinguish competing job evidence from unrelated Microdata on a board page."""
    return bool(_scopes(soup, 1))


def _properties(scope: Tag, depth: int = 0) -> Iterator[Tag]:
    # Only descend through ordinary markup. Each nested itemscope owns its own properties.
    if depth >= _MAX_DEPTH:
        raise _InvalidItem
    for child in scope.children:
        if not isinstance(child, Tag) or hidden_job_element(child):
            continue
        if child.has_attr("itemprop"):
            yield child
        if not child.has_attr("itemscope"):
            yield from _properties(child, depth + 1)


def _scalar(tag: Tag, key: str) -> str:
    attr = {"meta": "content", "data": "value", "meter": "value"}.get(tag.name)
    if tag.name in {"a", "area", "link"}:
        if key != "url" or tag.has_attr("download") or "nofollow" in str(tag.get("rel", "")).casefold():
            raise _InvalidItem
        attr = "href"
    elif key == "url" and tag.name != "meta":
        raise _InvalidItem
    elif tag.name == "time" and tag.has_attr("datetime"):
        attr = "datetime"
    elif tag.name in {"audio", "video", "img", "iframe", "embed", "object", "source", "track"}:
        raise _InvalidItem
    if attr:
        return str(tag.get(attr, "")).strip()
    if tag.find(attrs={"itemscope": True}) is not None:
        raise _InvalidItem
    return tag.get_text(" ", strip=True)


def _value(tag: Tag, key: str) -> str | dict:
    if tag.has_attr("itemscope"):
        if key not in _CHILDREN or _job_type(tag.get("itemtype")):
            raise _InvalidItem
        return _read(tag, _CHILDREN[key])
    value = _scalar(tag, key)
    if len(value) > (_MAX_DESCRIPTION if key == "description" else _MAX_VALUE):
        raise _InvalidItem
    if key == "url" and not value:
        raise _InvalidItem
    return value


def _put(record: dict, key: str, value: str | dict) -> None:
    if key in _REPEATED:
        record.setdefault(key, []).append(value)
    elif key in record and record[key] != value:
        raise _InvalidItem
    else:
        record[key] = value


def _read(scope: Tag, allowed: frozenset[str]) -> dict:
    if scope.has_attr("itemref"):
        raise _InvalidItem  # References outside the card could supply another vacancy's fields.
    record: dict = {}
    for number, tag in enumerate(_properties(scope)):
        if number >= _MAX_PROPERTIES:
            raise _InvalidItem
        for key in allowed.intersection(str(tag["itemprop"]).split()):
            _put(record, key, _value(tag, key))
    return record


def _posting(scope: Tag, fields: frozenset[str]) -> dict | None:
    if not visible_job_element(scope) or any(_job_type(p.get("itemtype")) for p in scope.parents):
        return None
    try:
        job = _read(scope, fields)
    except _InvalidItem:
        return None
    if not job.get("title"):
        return None
    return {"@type": "JobPosting", **job}


def directory_items(soup: BeautifulSoup, limit: int) -> Iterator[dict]:
    """Yield vacancy references for the normal same-host URL and expiry checks."""
    for scope in _scopes(soup, limit):
        if scope.find(attrs={"itemscope": True, "itemtype": _job_type}):
            continue
        if job := _posting(scope, _LINK_FIELDS):
            yield job


def _primary_heading(soup: BeautifulSoup, item: Tag, title: str) -> bool:
    headings = soup.find_all("h1", limit=2)
    if len(headings) != 1 or item.find("h1") is not headings[0]:
        return False
    heading = headings[0]
    return (not heading.find_parent("a", href=True) and not heading.find("a", href=True)
            and same_text(heading.get_text(" ", strip=True), title))


def single_posting(soup: BeautifulSoup, page_url: str) -> dict | None:
    """Decode one self-contained job for subsequent verification against the fetched URL."""
    items = _scopes(soup, 2)
    if len(items) != 1 or not (job := _posting(items[0], _JOB_FIELDS)):
        return None
    if any(p.name == "aside" for p in items[0].parents):
        return None
    if "url" not in job:
        if items[0].has_attr("itemid"):
            return None
        return job if "identifier" in job or _primary_heading(soup, items[0], job["title"]) else None
    raw = job["url"]
    if not raw.isprintable() or "#" in raw:
        return None
    base = soup.find("base", href=True)
    try:
        location = urljoin(page_url, str(base["href"])) if base else page_url
        job["url"] = urljoin(location, raw)
    except ValueError:
        return None
    return job
