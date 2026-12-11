"""Parse country and locality evidence from structured job location fields."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.city_countries import CITY_COUNTRIES, STATE_COUNTRIES
from ultron.core.rules.hard_filters_data import ONSITE_TERMS
from ultron.core.rules.term_matching import normalize_text

PLACE_LIST_SEPARATOR = re.compile(r"[;|/\n]")
_MAX_ENTRY_CHARS = 300


def bare_city_countries(fields: str, *, strict: bool = False) -> list[str]:
    """The countries of the list entries that are a bare major city ("Milan; Dublin") or end in one after a
    locality ("St Leonards, Sydney"), in order. "London, Ontario" ends in a region the table cannot vouch for; an
    entry ending in a city counts each city among its pieces ("Dublin, Milan" names both countries).
    Strict confirmation requires a fully resolved list and leaves coded prefixes to the country checks.
    """
    countries: list[str] = []
    entry_words = _without_locality_mode if strict else _entry_words
    for entry in PLACE_LIST_SEPARATOR.split(fields):
        if strict and any(_CODE_PREFIXED_CITY_RE.match(entry_words(part)) for part in entry.split(",")):
            continue
        if (city := _entry_city(entry_words(entry))) is not None:
            countries.append(CITY_COUNTRIES[city])
            continue
        raw_pieces = entry[:_MAX_ENTRY_CHARS].split(",") if "," in entry else []
        pieces = [_entry_city(entry_words(piece)) for piece in raw_pieces]
        if pieces and pieces[-1] is not None and (not strict or all(pieces)):
            countries.extend(CITY_COUNTRIES[city] for city in pieces if city is not None)
        elif pieces and pieces[0] is not None and _states_of(raw_pieces[1:], CITY_COUNTRIES[pieces[0]]):
            countries.append(CITY_COUNTRIES[pieces[0]])  # "Chennai, Tamil Nadu": the city and its own state
    return countries


def _states_of(pieces: list[str], country: str) -> bool:
    """Whether every piece names a state of ``country`` (``STATE_COUNTRIES``): "London, Ontario" names none of the
    United Kingdom's, so its city is left alone."""
    return bool(pieces) and all(STATE_COUNTRIES.get(_entry_words(piece)) == country for piece in pieces)


# A note in brackets after a place that gives a former or other name ("Chennai (ex Madras)") is not part of its name.
# Any other bracket keeps its words: "London (Ontario)" or "London (ON)" names a region the table cannot vouch for,
# and "Stockholm (HQ)" an office word. Matched on folded text; bounded and linear.
_BRACKETED_NOTE = re.compile(
    r"\([ \t]{0,3}(?:ex|formerly|former|previously|aka|also known as|antes|antiguo|antigua|ehemals|fruher"
    r"|anciennement)\b[^()]{0,100}\)"
)


def _entry_words(entry: str) -> str:
    return " ".join(re.findall(r"[\w-]+", _BRACKETED_NOTE.sub(" ", normalize_text(entry[:_MAX_ENTRY_CHARS]))))


# An office word after the city ("Stockholm HQ") or a country-code prefix before it ("PL-Warsaw-Lixa C",
# "DE-Berlin-Trion Building") still names only that city (campaign E15).
_OFFICE_WORDS = frozenset({"hq", "office", "offices", "campus", "headquarters", "hub"})
_CODE_PREFIXED_CITY_RE = re.compile(r"[a-z]{2}-([a-z]+)-")


def _office_place_words(entry: str) -> list[str]:
    words = entry.split()
    while words and words[-1] in _OFFICE_WORDS:
        words.pop()
    return words


def _entry_city(entry: str) -> str | None:
    words = _office_place_words(entry)
    bare = " ".join(words)
    if bare in CITY_COUNTRIES:
        return bare
    # "Taipei City" names Taipei; "Mexico City" is a key of its own, read above.
    if len(words) > 1 and words[-1] == "city" and (city := " ".join(words[:-1])) in CITY_COUNTRIES:
        return city
    coded = _CODE_PREFIXED_CITY_RE.match(entry)
    return coded.group(1) if coded and coded.group(1) in CITY_COUNTRIES else None


_LOCALITY_WORK_MODES = tuple(sorted((*ONSITE_TERMS, "hybrid"), key=lambda mode: (-len(mode), mode)))


def _without_locality_mode(part: str) -> str:
    words = _entry_words(part)
    for mode in _LOCALITY_WORK_MODES:
        if words.endswith(f" {mode}"):
            return words.removesuffix(f" {mode}").removesuffix(" -")
        if words.startswith(f"{mode} "):
            return words.removeprefix(f"{mode} ").removeprefix("- ")
    return words


def home_locality_evidence(
    location: str,
    remote_text: str,
    home_countries: Iterable[str],
    *,
    localities: Iterable[str],
    include_city_table: bool = True,
) -> str:
    """Return evidence of a home locality, using any explicit locality terms supplied by the caller."""
    homes = set(home_countries)
    home_localities = set(localities)
    for raw_entry in PLACE_LIST_SEPARATOR.split(f"{location}\n{remote_text}"):
        entry = raw_entry.strip()
        if len(entry) > _MAX_ENTRY_CHARS:
            continue
        if include_city_table and homes.intersection(bare_city_countries(entry, strict=True)):
            return entry
        if home_localities:
            parts = {" ".join(_office_place_words(_without_locality_mode(part))) for part in entry.split(",")}
            if parts & home_localities and parts <= home_localities | homes:
                return entry
    return ""
