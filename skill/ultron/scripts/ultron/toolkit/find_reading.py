"""Reading the postings of ``ultron find`` live and handing them over in parts, so a stopped search keeps what it has.

A part is ready when nearly every posting before its end has its answer; the few that are slow come in a later one.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from ultron.core.ats.page_access import needs_browser
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.rules.role_evidence import role_proof
from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.discover import seed_key
from ultron.toolkit.inspect import InspectionSession, cache_postings
from ultron.toolkit.live_boards import LiveBoards
from ultron.toolkit.search import flag_memory, listed_cache_row

READ_SECONDS = 75.0
WORKERS = 16
PART = 80
MAX_LATE = 10  # postings without an answer that a part may leave for a later one
PACED_VENDORS = frozenset({"workday"})
SHOWN = ("title", "company", "location")
_CLOSED = frozenset({"closed", "rejected"})


def checked(dossier: dict) -> bool:
    """Whether the posting was seen open during this search, on its page or on its employer's board."""
    return dossier["status"] == "open" or bool(dossier.get("on_board"))


@dataclass(slots=True)
class Part:
    """Postings of the table in the map's order and their text by identity."""

    found: list[dict] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)


class Reading:
    """One live reading of ``listed`` postings: closed ones go out, what else their employers have open comes in."""

    def __init__(self, run: dict, listed: list[dict], known_ids: Iterable[str], *, new_only: bool) -> None:
        self.run, self.new_only = run, new_only
        self._proves = role_proof(run["profile_snapshot"])
        self.counts = {"open": 0, "closed": 0, "not_read": 0, "other_roles": 0, "more_from_their_employers": 0}
        self._waiting = [(dossier, extract_seed_from_url(dossier["url"], "")) for dossier in listed]
        self._answered = {dossier["url"] for dossier in listed if needs_browser(dossier["url"])}
        self._pages: dict[str, dict] = {}
        self._cached: dict[str, dict] = {}
        self._more: dict[str, list[dict]] = {}
        self._seen: set[object] = set(known_ids)

    def parts(self, live: LiveBoards, budget: VendorBudget | None) -> Iterator[Part]:
        """The table's postings, in parts of about ``PART`` as soon as each is complete."""
        session = InspectionSession(self.run, False, {}, postings_only=True, max_fallbacks=0, workers=WORKERS,
                                    vendor_budget=budget, paced_vendors=PACED_VENDORS, live=live,
                                    deadline=time.monotonic() + READ_SECONDS)
        targets = [(dossier["url"], dossier["company"]) for dossier, _seed in self._waiting
                   if dossier["url"] not in self._answered]
        for batch in session.stream(targets):
            self._answered.update(batch.asked)
            self._take(batch.dossiers, batch.cache)
            while ready := self._ready():
                yield self._part(ready)
        if self._waiting:
            yield self._part(self._waiting)

    def _take(self, dossiers: list[dict], cache: list[dict]) -> None:
        self._cached.update((row["identity_key"], row) for row in cache)
        for dossier in dossiers:
            if dossier.get("via") == "same_board":
                self._more.setdefault(str(dossier.get("board")), []).append(dossier)
            else:
                self._pages[dossier.get("found_at") or dossier["url"]] = dossier

    def _ready(self) -> list[tuple]:
        """The next full part, or nothing while too many postings before its end have no answer."""
        head, late = [], 0
        for item in self._waiting:
            dossier, seed = item
            if dossier["url"] in self._answered:
                head.append(item)
            elif seed is None or seed.ats not in PACED_VENDORS:
                late += 1
            if late > MAX_LATE:
                return []
            if len(head) == PART:
                return head
        return []

    def _part(self, items: list[tuple]) -> Part:
        taken = {dossier["url"] for dossier, _seed in items}
        self._waiting = [item for item in self._waiting if item[0]["url"] not in taken]
        part, unread = Part(), []
        for dossier, seed in items:
            page = self._pages.get(dossier["url"])
            if page is not None and page["status"] in _CLOSED:
                self.counts["closed"] += 1
            else:
                shown = self._shown(dossier, page)
                if not self._proves(dossier["title"], self._text(shown)):
                    self.counts["other_roles"] += 1
                else:
                    self.counts["open" if checked(shown) else "not_read"] += 1
                    if shown is dossier:
                        unread.append(listed_cache_row(dossier, set()))
                    self._add(part, shown)
            # Also after a closed posting: its employer may have opened another one since the map was made.
            for other in self._siblings(seed_key(seed)) if seed else ():
                self.counts["more_from_their_employers"] += self._add(part, other)
        read = [self._cached[dossier["id"]] for dossier in part.found if dossier["id"] in self._cached]
        cache_postings(self.run["profile_slug"], [*unread, *read])
        return part

    def _add(self, part: Part, dossier: dict) -> bool:
        role = tuple(str(dossier.get(key)).casefold() for key in SHOWN)
        if dossier["id"] in self._seen or role in self._seen:
            return False
        self._seen.update((dossier["id"], role))
        part.found.append(dossier)
        part.texts[dossier["id"]] = self._text(dossier)
        return True

    def _text(self, dossier: dict) -> str:
        row = self._cached.get(dossier["id"])
        return str(row["job"].get("body_text") or "") if row else ""

    def _shown(self, listed: dict, page: dict | None) -> dict:
        """What the table shows of a posting: its reading, named as the map names it, or the map's row alone."""
        if page is None or (page["status"] != "open" and not page.get("on_board")):
            return listed
        # The map names the posting more cleanly than many pages do ("Location (City)").
        shown = {**page, **{key: listed[key] for key in SHOWN if listed.get(key)}}
        if row := self._cached.get(shown["id"]):  # the shortlist saves what the table showed
            row["job"].update({key: shown[key] for key in SHOWN})
        return shown

    def _siblings(self, board: str) -> list[dict]:
        """The board's other postings that fit, which the map does not rank here."""
        others = self._more.pop(board, [])
        flag_memory(self.run["profile_slug"], others)
        return [dossier for dossier in others if not self.new_only or dossier["memory"] == "new"]
