"""Find the publication date of a posting in free text.

The first date in a page is often a cookie banner or "last updated" stamp, so a date
next to a publication label wins, and dates labelled as updates or deadlines are skipped.
Dates are returned in ISO ``YYYY-MM-DD`` form; a match that is not a real calendar date
is ignored.
"""

from __future__ import annotations

import re
from datetime import date, datetime

DATE_RE = re.compile(
    r"(20\d{2}[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])\b"
    r"|\b\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2}\b)"
)
_NUMERIC_DATE_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})")
_WORD_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})")
# English and Spanish month names and abbreviations, matching the posting labels above.
_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("january", "jan", "enero", "ene"),
            ("february", "feb", "febrero"),
            ("march", "mar", "marzo"),
            ("april", "apr", "abril", "abr"),
            ("may", "mayo"),
            ("june", "jun", "junio"),
            ("july", "jul", "julio"),
            ("august", "aug", "agosto", "ago"),
            ("september", "sep", "sept", "septiembre", "setiembre"),
            ("october", "oct", "octubre"),
            ("november", "nov", "noviembre"),
            ("december", "dec", "diciembre", "dic"),
        ),
        start=1,
    )
    for name in names
}

_POSTING_DATE_LABEL_RE = re.compile(
    r"date posted|fecha de publicaci[oó]n|\bposted\b|\bpublished\b|\bpublicado\b",
    re.IGNORECASE,
)
_NON_POSTING_DATE_LABEL_RE = re.compile(
    r"valid until|\bupdated\b|\bmodified\b|\bactualizado\b|\bexpires\b|\bdeadline\b",
    re.IGNORECASE,
)


def _same_line_prefix(text: str, start: int, limit: int) -> str:
    window_start = max(0, start - limit)
    line_start = max(text.rfind("\n", window_start, start), text.rfind("\r", window_start, start)) + 1
    return text[max(line_start, window_start):start]


def _iso_date(raw: str) -> str | None:
    """Return the ISO form of a ``DATE_RE`` match, or None when it is not a real date."""
    numeric = _NUMERIC_DATE_RE.fullmatch(raw)
    if numeric:
        year, month, day = (int(part) for part in numeric.groups())
    else:
        worded = _WORD_DATE_RE.fullmatch(raw)
        month = _MONTHS.get(worded.group(2).lower(), 0) if worded else 0
        if not worded or not month:
            return None
        day, year = int(worded.group(1)), int(worded.group(3))
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _iso_matches(text: str) -> list[tuple[int, str]]:
    """Return the start offset and ISO date of every real date in ``text``."""
    found = []
    for match in DATE_RE.finditer(text):
        iso = _iso_date(match.group(1))
        if iso:
            found.append((match.start(), iso))
    return found


def posting_date_from_text(text: str, *, require_label: bool = False) -> str | None:
    """Return the ISO publication date found in ``text``, or None."""
    matches = _iso_matches(text)
    for start, iso in matches:
        prefix = _same_line_prefix(text, start, 40)
        update = list(_NON_POSTING_DATE_LABEL_RE.finditer(prefix))
        if update:
            prefix = prefix[update[-1].end():]
        if _POSTING_DATE_LABEL_RE.search(prefix):
            return iso
    if require_label:
        return None
    for start, iso in matches:
        if _NON_POSTING_DATE_LABEL_RE.search(_same_line_prefix(text, start, 30)):
            continue
        return iso
    return None


def iso_vacancy_date(value: object) -> str | None:
    """Return the calendar date of an ISO date or timestamp."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][^\r\n]{1,32})?", value):
        return None
    try:
        return (datetime.fromisoformat(value).date() if len(value) > 10 else date.fromisoformat(value)).isoformat()
    except ValueError:
        return None
