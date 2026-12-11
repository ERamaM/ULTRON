"""Tell a page's location label (a field name or a search box) from a location, and read the value after it."""

from __future__ import annotations

import re
from itertools import pairwise

from ultron.core.extractors.text import collapse_whitespace

# A field name alone on its line: "Location:", "Primary Location", "City:", "Job locations" (A/B session ab-rn2). Its
# value is on the next line. A bare plural ("Locations") is a menu entry (``_CAPTION_RE``).
_FIELD_RE = re.compile(
    r"(?:(?:primary|job|work|office)\s)?(?:location|city|ubicaci[oó]n|ciudad)\s?:?|(?:job|work)\slocations\s?:?"
)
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
# A form placeholder starts with a prompt word ("Select a city", "All locations", "Choose country").
_PROMPT_WORDS = frozenset({"select", "choose", "enter", "pick", "search", "filter", "all", "any"})
_PLACE_NOUNS = frozenset({
    "city", "cities", "location", "locations", "country", "countries", "region", "regions", "state", "states",
})
# The next field's name, written without a colon ("Job Type", "Req ID"), ends in one of these.
_FIELD_NOUNS = frozenset({
    "type", "id", "date", "function", "category", "level", "department", "title", "number", "code", "status",
    "schedule", "shift",
})
# Lower-case words a place name may hold ("Rio de Janeiro", "Ciudad de la Paz").
_NAME_CONNECTORS = frozenset({"de", "del", "la", "le", "les", "do", "da", "dos", "das", "di", "of", "the", "am", "an"})
_MAX_NAME_WORDS = 4
_MAX_VALUE_CHARS = 80
_MAX_VALUE_WORDS = 8


def is_location_label(text: str) -> bool:
    """Whether ``text`` is only a location label or search caption, with no place in it."""
    low = collapse_whitespace(text).casefold()
    return bool(_FIELD_RE.fullmatch(low) or _CAPTION_RE.fullmatch(low))


def _is_widget_or_field(low: str) -> bool:
    """Whether a lower-cased line is a filter widget, a form placeholder or the next field's name."""
    words = low.split()
    return bool(not words or low in _WIDGET_WORDS or words[0] in _PROMPT_WORDS
                or (words[-1] in _PLACE_NOUNS and len(words) > 1) or words[-1] in _FIELD_NOUNS)


def _plausible_value(line: str) -> bool:
    return (
        bool(line) and len(line) <= _MAX_VALUE_CHARS and len(line.split()) <= _MAX_VALUE_WORDS
        and not line.endswith(":") and not _is_widget_or_field(line.casefold()) and not is_location_label(line)
        and any(char.isalpha() for char in line) and line.count(".") < 2 and "://" not in line
    )


def reads_as_place_name(value: str) -> bool:
    """Whether ``value`` is written like a place name: a few capitalized words ("Kuala Lumpur", "Massy")."""
    words = collapse_whitespace(value).replace("-", " ").split()
    return 0 < len(words) <= _MAX_NAME_WORDS and not value.rstrip().endswith(".") and all(
        word[0].isupper() or word in _NAME_CONNECTORS for word in words)


def value_after_location_label(lines: list[str]) -> str:
    """The first plausible place on the line right after a bare location label ("Location:" then "Lyon, FR").

    Career sites (SAP SuccessFactors / jobs2web, Workday, iCIMS) render a field's name and value on separate
    lines, and their search forms carry captions such as "Search by Location". A caption followed by a filter
    widget ("All"), a placeholder ("Select a city") or another field name ("Req ID:", "Job Type") gives no value.
    """
    for label, value in pairwise(lines):
        if _FIELD_RE.fullmatch(collapse_whitespace(label).casefold()):
            clean = collapse_whitespace(value)
            if _plausible_value(clean):
                return clean
    return ""



_POSTAL_STREET_RE = re.compile(r"[^\W\d_][\w .'-]{0,60} [0-9]{1,5}[a-z]?", re.IGNORECASE)
_MAX_POSTAL_HEADER_LINES = 12


def postal_location_after_hybrid(lines: list[str]) -> str:
    """Read the locality from a street and postal code directly after a header's Hybrid badge."""
    for label, address in pairwise(lines[:_MAX_POSTAL_HEADER_LINES]):
        if label.casefold() != "hybrid":
            continue
        street, comma, postal = collapse_whitespace(address[:_MAX_VALUE_CHARS + 1]).partition(",")
        postcode, _, locality = postal.strip().partition(" ")
        if (
            len(address) <= _MAX_VALUE_CHARS
            and comma
            and _POSTAL_STREET_RE.fullmatch(street)
            and len(postcode) == 5 and postcode.isascii() and postcode.isdigit()
            and locality[:1].isupper() and locality.replace(" ", "").replace("-", "").isalpha()
        ):
            return locality
    return ""


_WORK_LOCATION_FIELD_RE = re.compile(r"(?:primary |job |work )?location")


def explicit_work_location(text: str) -> str:
    """Read an unambiguous inline job-location field from a posting description."""
    locations: dict[str, str] = {}
    for line in text.splitlines():
        label, separator, value = line.partition(":")
        if not separator or not _WORK_LOCATION_FIELD_RE.fullmatch(collapse_whitespace(label).casefold()):
            continue
        place = collapse_whitespace(value)
        # A labelled country can end in a field word, as in "United States".
        if _plausible_value(place) or (len(place) <= _MAX_VALUE_CHARS and reads_as_place_name(place)):
            locations.setdefault(place.casefold(), place)
    return next(iter(locations.values())) if len(locations) == 1 else ""
