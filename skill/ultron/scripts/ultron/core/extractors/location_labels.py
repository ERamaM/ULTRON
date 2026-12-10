"""Tell a page's location label (a field name or a search box) from a location, and read the value after it."""

from __future__ import annotations

import re
from itertools import pairwise

from ultron.core.extractors.text import collapse_whitespace

# A field name alone on its line: "Location:", "Primary Location", "City:". Its value is on the next line.
_FIELD_RE = re.compile(r"(?:(?:primary|job|work|office)\s)?(?:location|city|ubicaci[oó]n|ciudad)\s?:?")
# A search-box caption ("Search by Location") or a menu entry ("Locations", "Additional Locations"). What follows
# it is a form widget, the site menu or a list, never the posting's own place.
_CAPTION_RE = re.compile(
    r"(?:search|filter|jobs)\s(?:by\s)?(?:location|city|ubicaci[oó]n|ciudad)s?"
    r"|(?:(?:additional|other|our)\s)?(?:locations|cities|ubicaciones|ciudades)\s?:?",
)
# Filter widgets and buttons that follow a label on career-site search forms, never a place.
_WIDGET_WORDS = frozenset({
    "all", "any", "clear", "select", "none", "search", "loading...", "show more options", "radius", "distance",
    "add", "remove", "go",
})
_MAX_VALUE_CHARS = 80
_MAX_VALUE_WORDS = 8


def is_location_label(text: str) -> bool:
    """Whether ``text`` is only a location label or search caption, with no place in it."""
    low = collapse_whitespace(text).casefold()
    return bool(_FIELD_RE.fullmatch(low) or _CAPTION_RE.fullmatch(low))


def _plausible_value(line: str) -> bool:
    low = line.casefold()
    return (
        bool(line) and len(line) <= _MAX_VALUE_CHARS and len(line.split()) <= _MAX_VALUE_WORDS
        and not line.endswith(":") and low not in _WIDGET_WORDS and not is_location_label(line)
        and any(char.isalpha() for char in line) and line.count(".") < 2 and "://" not in line
    )


def value_after_location_label(lines: list[str]) -> str:
    """The first plausible place on the line right after a bare location label ("Location:" then "Lyon, FR").

    Career sites (SAP SuccessFactors / jobs2web, Workday, iCIMS) render a field's name and value on separate
    lines, and their search forms carry captions such as "Search by Location". A caption followed by a filter
    widget ("All") or by another field name ("Req ID:") gives no value.
    """
    for label, value in pairwise(lines):
        if _FIELD_RE.fullmatch(collapse_whitespace(label).casefold()):
            clean = collapse_whitespace(value)
            if _plausible_value(clean):
                return clean
    return ""
