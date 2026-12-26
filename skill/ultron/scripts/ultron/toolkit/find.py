"""``ultron find``: one command from a profile to a short table of open postings, and one more to save the choice.

ULTRON does the work that needs no judgment: the local map says which employers have the profile's roles, their boards
and pages are read live, closed postings go out, new ones of the same employers come in, and one line is printed per
posting. The agent reads the table and answers with line numbers, so it neither reads pages nor writes rows. The table is
kept under ``ULTRON_HOME`` until the choice is saved.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ultron.core import presets
from ultron.core.ats.page_access import needs_browser, unread_reason
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.discovery.demand import family_titles
from ultron.core.discovery.localized_queries import market_languages
from ultron.core.feeds.open_index import SOURCE_ID
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.language_requirements import valid_spoken_languages
from ultron.core.rules.posting_language import NAMES, language_passage, written_language
from ultron.core.rules.seniority_levels import max_experience_years
from ultron.infra import home
from ultron.infra.fs import atomic_write_text
from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.board_map import map_rows
from ultron.stages.discover import seed_key
from ultron.toolkit.index_batch import ranked_listings
from ultron.toolkit.inspect import InspectionSession, cache_postings, run_context
from ultron.toolkit.live_boards import LiveBoards
from ultron.toolkit.search import flag_memory, listed_cache_row
from ultron.toolkit.shortlist import save_shortlist

DEFAULT_LIMIT = 240
MAX_LIMIT = 400
READ_SECONDS = 75.0
WORKERS = 16
PACED_VENDORS = frozenset({"workday"})
MAX_YEARS = 15  # a larger number is about the employer ("over 19 years of experience")
TABLE_FILE = "find.json"
COLUMNS = "n|title|company|place|years|pay|notes"
_TITLE, _COMPANY, _PLACE, _NOTE = 90, 32, 48, 90
_SHOWN = ("title", "company", "location")
_CLOSED = frozenset({"closed", "rejected"})
MIN_TEXT = 200  # a shorter text is a page that showed little more than its title
NOT_CHECKED = "listed in the daily index, page not checked"
_US_DOLLARS = re.compile(r"\bUSD\b|US\$|\bU\.?S\.? [Dd]ollar|United States")
_RANGE = re.compile(r"(\d{1,4})(?:-(\d{1,4}))?")


class SelectionError(ValueError):
    """The chosen line numbers do not name lines of the last table."""


def _table_path(profile_slug: str):
    return home.ultron_home() / "toolkit" / profile_slug / TABLE_FILE


def _table_rows(profile_slug: str) -> list[dict]:
    try:
        return json.loads(_table_path(profile_slug).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SelectionError("there is no table yet: run `ultron find` without --offset first") from exc


def _cell(value: object, limit: int) -> str:
    # Posting text is outside data: no control or invisible character may reach the terminal.
    text = "".join(" " if unicodedata.category(char) in {"Cc", "Cf"} else char for char in str(value or ""))
    return " ".join(text.replace("|", "/").split())[:limit]


def _known_languages(profile: dict) -> set[str]:
    spoken = (profile.get("criteria") or {}).get("spoken_languages")
    return set(spoken) if valid_spoken_languages(spoken) else set(market_languages(profile))


def _language_notes(body: str, known: set[str]) -> list[str]:
    written = written_language(body)
    notes = [f"written in {NAMES[written]}"] if written and written not in known else []
    passage = language_passage(body, known)
    return [*notes, f'language: "{_cell(passage, 110)}"'] if passage else notes


def _note(dossier: dict, body: str, *, known: set[str], remote: bool, family: bool) -> str:
    """What the other columns do not tell: doubts first, then the words that settle the place or the role."""
    if dossier["status"] != "open" and dossier.get("on_board"):
        return "open on the employer's board, text not read"
    if dossier["status"] != "open":
        return unread_reason(dossier["url"])
    notes = ["asks for another language"] if dossier.get("required_language_mismatch") else []
    notes.extend(_language_notes(body, known))
    if len(body) < MIN_TEXT:
        notes.append("page shows no text")
    if remote:
        notes.append(_cell(dossier.get("applicant_locations") or dossier.get("geo_excerpt"), _NOTE))
    if not family:
        notes.append(_cell(dossier.get("role_excerpt"), _NOTE))
    return "; ".join(note for note in notes if note)


def _line(number: int, dossier: dict, body: str, *, known: set[str], remote: bool, family: bool) -> str:
    years = int(max_experience_years(body.lower()) or 0)
    pay = str(dossier.get("salary") or "")
    if pay.startswith("USD") and not _US_DOLLARS.search(body):
        pay = pay.removeprefix("USD ") + " (currency not stated)"  # a bare "$" is also the sign of pesos
    return "|".join((str(number), _cell(dossier["title"], _TITLE), _cell(dossier["company"], _COMPANY),
                     _cell(dossier.get("location"), _PLACE), f"{years}+" if 0 < years <= MAX_YEARS else "",
                     _cell(pay, 44), _note(dossier, body, known=known, remote=remote, family=family)))


@dataclass(slots=True)
class _Reading:
    """The table's postings in order, their text by identity, and how many were open, closed or not read."""

    found: list[dict]
    texts: dict[str, str]
    counts: dict[str, int]


def _shown(listed: dict, page: dict | None, cached: dict[str, dict]) -> dict:
    """What the table shows of a posting: its reading, named as the map names it, or the map's row alone."""
    if page is None or (page["status"] != "open" and not page.get("on_board")):
        return listed
    # The map names the posting more cleanly than many pages do ("Location (City)").
    shown = {**page, **{key: listed[key] for key in _SHOWN if listed.get(key)}}
    if row := cached.get(shown["id"]):  # the shortlist saves what the table showed
        row["job"].update({key: shown[key] for key in _SHOWN})
    return shown


def _more_by_board(profile_slug: str, dossiers: list[dict], new_only: bool) -> dict[str, list[dict]]:
    """The boards' other postings that fit, which the map does not rank here, by board."""
    more = [dossier for dossier in dossiers if dossier.get("via") == "same_board"]
    flag_memory(profile_slug, more)
    boards: dict[str, list[dict]] = {}
    for dossier in more:
        if not new_only or dossier["memory"] == "new":
            boards.setdefault(str(dossier.get("board")), []).append(dossier)
    return boards


def _checked(dossier: dict) -> bool:
    """Whether the posting was seen open during this search, on its page or on its employer's board."""
    return dossier["status"] == "open" or bool(dossier.get("on_board"))


def _read(run: dict, listed: list[dict], known_ids: set[str], live: LiveBoards, *, new_only: bool,
          budget: VendorBudget | None) -> _Reading:
    """Read ``listed`` live: closed postings go out and what else their employers have open now comes in."""
    session = InspectionSession(run, False, {}, postings_only=True, max_fallbacks=0, workers=WORKERS, vendor_budget=budget,
                                paced_vendors=PACED_VENDORS, live=live, deadline=time.monotonic() + READ_SECONDS)
    batch = session.inspect([(dossier["url"], dossier["company"]) for dossier in listed
                             if not needs_browser(dossier["url"])])
    pages = {dossier.get("found_at") or dossier["url"]: dossier for dossier in batch.dossiers
             if dossier.get("via") != "same_board"}
    cached = {row["identity_key"]: row for row in batch.cache}
    more = _more_by_board(run["profile_slug"], batch.dossiers, new_only)
    counts = {"open": 0, "closed": 0, "not_read": 0, "more_from_their_employers": 0}
    found, unread, seen = [], [], set(known_ids)

    def add(dossier: dict) -> bool:
        role = tuple(str(dossier.get(key)).casefold() for key in _SHOWN)
        if dossier["id"] in seen or role in seen:
            return False
        seen.update((dossier["id"], role))
        found.append(dossier)
        return True

    for dossier in listed:
        page = pages.get(dossier["url"])
        if page is not None and page["status"] in _CLOSED:
            counts["closed"] += 1
        else:
            shown = _shown(dossier, page, cached)
            counts["open" if _checked(shown) else "not_read"] += 1
            if shown is dossier:
                unread.append(listed_cache_row(dossier, set()))
            add(shown)
        # Also after a closed posting: its employer may have opened another one since the map was made.
        seed = extract_seed_from_url(dossier["url"], "")
        for other in more.pop(seed_key(seed), ()) if seed else ():
            counts["more_from_their_employers"] += add(other)
    cache_postings(run["profile_slug"], [*unread, *batch.cache])
    return _Reading(found, {key: str(row["job"].get("body_text") or "") for key, row in cached.items()}, counts)


def find_postings(profile_slug: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0, new_only: bool = True,
                  preset: str = presets.DEFAULT_PRESET, vendor_budget: VendorBudget | None = None) -> str:
    """The table of postings from ``offset`` on, as text: a header of ``key: value`` lines, then one line each."""
    previous = _table_rows(profile_slug) if offset else []
    run = run_context(profile_slug, preset)
    profile = run["profile_snapshot"]
    status, rows = map_rows(profile)
    ranked = ranked_listings(profile_slug, profile, rows, new_only=new_only)
    chosen = ranked[offset:offset + limit]
    reading = _read(run, chosen, {row["id"] for row in previous}, LiveBoards(profile, rows, [dossier["url"] for dossier in chosen]), new_only=new_only,
                    budget=vendor_budget)
    known = _known_languages(profile)
    remote = is_remote_required(profile.get("criteria"))
    in_family = family_titles(profile)
    path = _table_path(profile_slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps([*previous, *({"id": dossier["id"], "read": _checked(dossier)} for dossier in reading.found)]))
    end = offset + len(chosen)
    outcome = ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in reading.counts.items())
    head = [f"source: {SOURCE_ID} {' '.join(f'{key}={value}' for key, value in status.items())}",
            f"candidates: {len(ranked)}; opened {offset + 1}-{end}: {outcome}",
            f"next: --offset {end}" if end < len(ranked) else "next: none", COLUMNS]
    return "\n".join([*head, *(_line(number, dossier, reading.texts.get(dossier["id"], ""), known=known, remote=remote,
                                     family=in_family(dossier["title"]))
                               for number, dossier in enumerate(reading.found, len(previous) + 1))])


def parse_selection(text: str, total: int) -> list[int]:
    """The line numbers of ``text`` ("1-20,25,31"), in the order given."""
    numbers: dict[int, None] = {}
    for part in filter(None, (piece.strip() for piece in text.split(","))):
        match = _RANGE.fullmatch(part)
        first, last = (int(match[1]), int(match[2] or match[1])) if match else (0, 0)
        if not 1 <= first <= last <= total:
            raise SelectionError(f"'{part}' is not a line or range between 1 and {total}")
        numbers.update(dict.fromkeys(range(first, last + 1)))
    return list(numbers)


def _judged(line: dict, judgment: dict) -> dict:
    """The shortlist row of a table line. A page that was not read is said so in the results."""
    unread = {} if line["read"] else {"eligibility": "unknown", "fit_signals": [NOT_CHECKED]}
    return {"id": line["id"], **judgment, **unread}


def save_selection(profile_slug: str, *, top: str = "", keep: str = "", unsure: str = "", discard_rest: bool = False,
                   own: Iterable[dict] = (), preset: str = presets.DEFAULT_PRESET,
                   vendor_budget: VendorBudget | None = None) -> dict[str, Any]:
    """Save the chosen lines of the last table, best first, with the agent's ``own`` finds as shortlist rows."""
    table = _table_rows(profile_slug)
    taken: set[int] = set()
    rows: dict[str, list[dict]] = {}
    for name, text, judgment in (("top", top, {"verdict": "keep", "priority": 1}), ("keep", keep, {"verdict": "keep", "priority": 2}),
                                 ("unsure", unsure, {"verdict": "unsure"})):
        numbers = [number for number in parse_selection(text, len(table)) if number not in taken]
        taken.update(numbers)
        rows[name] = [_judged(table[number - 1], judgment) for number in numbers]
    extra = list(own)
    first = [row for row in extra if row.get("verdict") == "keep" and row.get("priority") == 1]
    rest = [row for row in extra if row not in first]
    dropped = [{"id": table[number - 1]["id"], "verdict": "discard", "discard_reason": "not chosen from the table"}
               for number in range(1, len(table) + 1) if number not in taken] if discard_rest else []
    return save_shortlist(profile_slug, [*rows["top"], *first, *rows["keep"], *rest, *rows["unsure"], *dropped], preset=preset,
                          vendor_budget=vendor_budget)
