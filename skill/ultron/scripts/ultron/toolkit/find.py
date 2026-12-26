"""``ultron find``: one command from a profile to a short table of open postings, and one more to save the choice.

ULTRON does the work that needs no judgment: it picks the postings of the employer-board index that may fit, opens their
pages in parallel, drops the closed ones and prints one line per posting. The agent reads the table and answers with line
numbers, so it neither reads pages nor writes rows. The table is kept under ``ULTRON_HOME`` until the choice is saved.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from typing import Any

from ultron.core import presets
from ultron.core.ats.page_access import needs_browser, unread_reason
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.feeds.open_index import SOURCE_ID
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.seniority_levels import max_experience_years
from ultron.infra import home
from ultron.infra.fs import atomic_write_text
from ultron.stages.open_index import board_index_rows
from ultron.toolkit.index_batch import ranked_listings
from ultron.toolkit.inspect import InspectionSession, cache_postings, run_context
from ultron.toolkit.search import listed_cache_row
from ultron.toolkit.shortlist import save_shortlist

DEFAULT_LIMIT = 240
MAX_LIMIT = 400
READ_SECONDS = 100.0
WORKERS = 16
PACED_VENDORS = frozenset({"workday"})
MAX_YEARS = 15  # a larger number is about the employer ("over 19 years of experience")
TABLE_FILE = "find.json"
COLUMNS = "n|title|company|place|years|pay|notes"
_TITLE, _COMPANY, _PLACE, _NOTE = 90, 32, 48, 150
_CLOSED = frozenset({"closed", "rejected"})
_US_DOLLARS = re.compile(r"\bUSD?\b|US\$|United States", re.IGNORECASE)
_RANGE = re.compile(r"(\d{1,4})(?:-(\d{1,4}))?")


class SelectionError(ValueError):
    """The chosen line numbers do not name lines of the last table."""


def _table_path(profile_slug: str):
    return home.ultron_home() / "toolkit" / profile_slug / TABLE_FILE


def _table_ids(profile_slug: str) -> list[str]:
    try:
        return json.loads(_table_path(profile_slug).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SelectionError("there is no table yet: run `ultron find` without --offset first") from exc


def _cell(value: object, limit: int) -> str:
    return " ".join(str(value or "").replace("|", "/").split())[:limit]


def _note(dossier: dict, *, remote: bool, family: bool) -> str:
    """What the other columns do not tell: doubts first, then the words that settle the place or the role."""
    if dossier["status"] != "open":
        return unread_reason(dossier["url"])
    notes = ["asks for another language"] if dossier.get("required_language_mismatch") else []
    if remote:
        notes.append(_cell(dossier.get("applicant_locations") or dossier.get("geo_excerpt"), _NOTE))
    if not family:
        notes.append(_cell(dossier.get("role_excerpt"), _NOTE))
    return "; ".join(note for note in notes if note)


def _line(number: int, dossier: dict, body: str, *, remote: bool, family: bool) -> str:
    years = int(max_experience_years(body.lower()) or 0)
    pay = str(dossier.get("salary") or "")
    if pay.startswith("USD") and not _US_DOLLARS.search(body):
        pay = pay.removeprefix("USD ") + " (currency not stated)"  # a bare "$" is also the sign of pesos
    return "|".join((str(number), _cell(dossier["title"], _TITLE), _cell(dossier["company"], _COMPANY),
                     _cell(dossier.get("location"), _PLACE), f"{years}+" if 0 < years <= MAX_YEARS else "",
                     _cell(pay, 44), _note(dossier, remote=remote, family=family)))


def _read(run: dict, listed: list[dict]) -> tuple[list[dict], dict[str, str], dict[str, int]]:
    """The postings of ``listed`` that are not closed, in order, with their text by identity and the outcome counts."""
    session = InspectionSession(run, False, {}, postings_only=True, max_fallbacks=0, workers=WORKERS,
                                paced_vendors=PACED_VENDORS, deadline=time.monotonic() + READ_SECONDS)
    batch = session.inspect([(dossier["url"], dossier["company"]) for dossier in listed
                             if not needs_browser(dossier["url"])])
    read = {dossier.get("found_at") or dossier["url"]: dossier for dossier in batch.dossiers}
    texts = {row["identity_key"]: str(row["job"].get("body_text") or "") for row in batch.cache}
    out, unread, seen = [], [], set()
    counts = {"open": 0, "closed": 0, "not_read": 0}
    for dossier in listed:
        page = read.get(dossier["url"])
        status = page["status"] if page else "failed"
        if status in _CLOSED:
            counts["closed"] += 1
            continue
        if status == "open":
            # The index names the posting more cleanly than many pages do ("Location (City)").
            shown = {**page, **{key: dossier[key] for key in ("title", "company", "location") if dossier.get(key)}}
        else:
            shown = dossier
            unread.append(listed_cache_row(dossier, set()))
        counts["open" if status == "open" else "not_read"] += 1
        role = (shown["company"].casefold(), shown["title"].casefold(), str(shown.get("location")).casefold())
        if shown["id"] in seen or role in seen:
            continue
        seen.update((shown["id"], role))
        out.append(shown)
    cache_postings(run["profile_slug"], [*unread, *batch.cache])
    return out, texts, counts


def find_postings(profile_slug: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0, new_only: bool = True,
                  preset: str = presets.DEFAULT_PRESET) -> str:
    """The table of postings from ``offset`` on, as text: a header of ``key: value`` lines, then one line each."""
    previous = _table_ids(profile_slug) if offset else []
    run = run_context(profile_slug, preset)
    profile = run["profile_snapshot"]
    status, rows = board_index_rows(profile)
    ranked = ranked_listings(profile_slug, profile, rows, new_only=new_only)
    chosen = ranked[offset:offset + limit]
    found, texts, counts = _read(run, chosen) if chosen else ([], {}, {"open": 0, "closed": 0, "not_read": 0})
    remote = is_remote_required(profile.get("criteria"))
    in_family = RoleFamilyTitles.from_profile(profile).matches
    path = _table_path(profile_slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps([*previous, *(dossier["id"] for dossier in found)]))
    end = offset + len(chosen)
    outcome = ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in counts.items())
    head = [f"source: {SOURCE_ID} {' '.join(f'{key}={value}' for key, value in status.items())}",
            f"candidates: {len(ranked)}; opened {offset + 1}-{end}: {outcome}",
            f"next: --offset {end}" if end < len(ranked) else "next: none", COLUMNS]
    return "\n".join([*head, *(_line(number, dossier, texts.get(dossier["id"], ""), remote=remote,
                                     family=in_family(dossier["title"]))
                               for number, dossier in enumerate(found, len(previous) + 1))])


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


def save_selection(profile_slug: str, *, top: str = "", keep: str = "", unsure: str = "", discard_rest: bool = False,
                   own: Iterable[dict] = (), preset: str = presets.DEFAULT_PRESET) -> dict[str, Any]:
    """Save the chosen lines of the last table, best first, with the agent's ``own`` finds as shortlist rows."""
    ids = _table_ids(profile_slug)
    taken: set[int] = set()
    rows: dict[str, list[dict]] = {}
    for name, text, judgment in (("top", top, {"verdict": "keep", "priority": 1}), ("keep", keep, {"verdict": "keep", "priority": 2}),
                                 ("unsure", unsure, {"verdict": "unsure"})):
        numbers = [number for number in parse_selection(text, len(ids)) if number not in taken]
        taken.update(numbers)
        rows[name] = [{"id": ids[number - 1], **judgment} for number in numbers]
    extra = list(own)
    first = [row for row in extra if row.get("verdict") == "keep" and row.get("priority") == 1]
    rest = [row for row in extra if row not in first]
    dropped = [{"id": ids[number - 1], "verdict": "discard", "discard_reason": "not chosen from the table"}
               for number in range(1, len(ids) + 1) if number not in taken] if discard_rest else []
    return save_shortlist(profile_slug, [*rows["top"], *first, *rows["keep"], *rest, *rows["unsure"], *dropped], preset=preset)
