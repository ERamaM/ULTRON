"""Which postings of an employer's live board belong in a profile's table, decided before any text is read.

The map of employers says whom to ask; the board says what is open now. A board may hold thousands of postings, so only
those the map already named and those with the profile's role in one of its places are cleaned and read.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.discovery.demand import family_titles
from ultron.core.feeds.open_index import excluded_title_terms, title_terms
from ultron.core.job_identity import canonical_job_identity
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.stages.watch import location_matches

# One request returns every open posting of an employer at these vendors.
LIVE_VENDORS = frozenset({"ashby", "bamboohr", "breezy", "factorial", "greenhouse", "homerun", "jazzhr", "jobvite", "lever",
                          "personio", "pinpoint", "recruitee", "teamtailor", "workable"})
_PLACE_BREAK = re.compile(r"[;|/]")


def _place(location: str) -> str:
    return " ".join(normalize_text(location).split())


def _places(location: str) -> set[str]:
    """The whole location and each place in it. The map's own rows count only whole: one of several places in a row
    ("Israel; Spain") need not fit the profile by itself."""
    return {_place(location), *(_place(part) for part in _PLACE_BREAK.split(location))} - {""}


class LiveBoards:
    """The filter of one search: the postings it asks for and what else fits ``profile``.

    A new posting must name a place that the map already holds for this profile. That is stricter than ruling out the
    places that are clearly wrong, which lets through every city ULTRON does not know.
    """

    def __init__(self, profile: Mapping[str, Any], rows: Iterable[Mapping[str, Any]]) -> None:
        rows = list(rows)
        self._profile = dict(profile)
        self._asked = {canonical_job_identity(row["url"]).identity_key for row in rows}
        self._places = {_place(str(row.get("location") or "")) for row in rows} - {""}
        self._words = title_terms(profile)
        self._excluded = excluded_title_terms(profile)
        self._in_family = family_titles(profile)

    def __call__(self, posting: AtsPosting) -> bool:
        """Whether ``posting`` was asked for or is another one for the table."""
        return canonical_job_identity(posting.apply_url).identity_key in self._asked or self._fits(posting)

    def _fits(self, posting: AtsPosting) -> bool:
        title = normalize_text(posting.title)
        return (any(all(word in title for word in words) for words in self._words)
                and not self._places.isdisjoint(_places(posting.location))
                and not find_terms(posting.title, self._excluded)
                and self._in_family(posting.title)
                and bool(location_matches([posting], self._profile)))
