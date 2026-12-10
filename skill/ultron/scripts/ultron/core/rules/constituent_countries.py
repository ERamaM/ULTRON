"""Constituent countries of a state, for a profile whose location scope names one of them and not the state.

A profile scoped to England takes jobs in England, but every spelling of the United Kingdom, Wales and Scotland
included, reads as its home country. ``other_constituent`` reads a posting whose location names only other
constituent countries of the same state ("Cardigan, Wales, United Kingdom") as limited to them (A/B session rn1).
Names are written the way ``normalize_text`` folds them: lower case, no accents.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.term_matching import find_terms, normalize_text

# (spellings of the state, its constituent countries).
CONSTITUENT_COUNTRIES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("united kingdom", "uk", "great britain", "britain"), ("england", "scotland", "wales", "northern ireland")),
)
_ENTRY_SPLIT_RE = re.compile(r"[;|/\n]")


def _scoped_constituents(preferred: Iterable[str]) -> list[tuple[frozenset[str], tuple[str, ...]]]:
    """For each state whose constituents the preferred places name while naming no spelling of the state itself:
    the constituents named and all of the state's constituents."""
    places = [normalize_text(str(place)) for place in preferred]
    scoped = []
    for state, parts in CONSTITUENT_COUNTRIES:
        if any(find_terms(place, state) for place in places):
            continue
        named = frozenset(part for part in parts if any(find_terms(place, (part,)) for place in places))
        if named:
            scoped.append((named, parts))
    return scoped


def _preferred_localities(preferred: Iterable[str]) -> tuple[str, ...]:
    """The preferred places that are neither a constituent country nor a spelling of its state ("Cardiff", "London")."""
    names = {name for state, parts in CONSTITUENT_COUNTRIES for name in (*state, *parts)}
    places = (normalize_text(str(place)).strip() for place in preferred)
    return tuple(place for place in places if place and place not in names)


def _entry_constituent(entry: str, parts: tuple[str, ...]) -> str | None:
    """The constituent a location entry names as one of its comma-separated pieces ("Cardigan, Wales, UK"), else
    ``None``: "Prince of Wales Hospital" or "New South Wales" name no constituent country."""
    pieces = {normalize_text(piece).strip() for piece in entry[:300].split(",")}
    return next((part for part in parts if part in pieces), None)


def other_constituent(fields: str, preferred: Iterable[str], accepted: Iterable[str] = ()) -> str | None:
    """The other constituent country a location field is limited to, or ``None``.

    Applies only when ``preferred`` names a constituent country ("South East England") and no spelling of its state.
    Every entry of the field must name a constituent outside that scope and outside the ``accepted`` eligibility
    terms; an entry in scope or naming no constituent ("St Austell, United Kingdom") leaves the field open, and so
    does a field naming one of the other preferred places ("Cardiff" for a profile preferring England and Cardiff).
    """
    preferred = list(preferred)
    if find_terms(normalize_text(fields or ""), _preferred_localities(preferred)):
        return None  # a place the profile names itself ("Cardiff" beside "England") is a home
    accepted_terms = {normalize_text(str(term)).strip() for term in accepted}
    entries = [entry for entry in _ENTRY_SPLIT_RE.split(fields or "") if entry.strip()]
    for named, parts in _scoped_constituents(preferred):
        found = [_entry_constituent(entry, parts) for entry in entries]
        others = [part for part in found if part and part not in named and part not in accepted_terms]
        if found and len(others) == len(found):
            return others[0]
    return None


def is_constituent_country(place: str) -> bool:
    """Whether ``place`` is a constituent country of a ``CONSTITUENT_COUNTRIES`` state ("wales")."""
    return any(place in parts for _state, parts in CONSTITUENT_COUNTRIES)
