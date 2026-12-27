"""``ultron find``: one command from a profile to a short table of open postings, and one more to save the choice.

ULTRON does the work that needs no judgment: the local map says which employers have the profile's roles, their boards
and pages are read live, closed postings go out, new ones of the same employers come in, and one line is printed per
posting. With the user's CV, each line also says how it fits. The agent reads the table and answers with line numbers, so it neither reads pages nor writes rows. The table is
kept under ``ULTRON_HOME`` until the choice is saved.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from ultron.core import presets
from ultron.core.ats.page_access import unread_reason
from ultron.core.discovery.demand import family_titles
from ultron.core.discovery.localized_queries import market_languages
from ultron.core.feeds.open_index import SOURCE_ID
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.language_requirements import valid_spoken_languages
from ultron.core.rules.posting_language import NAMES, language_passage, written_language
from ultron.core.rules.seniority_levels import max_experience_years
from ultron.cv.job_fit import JobFit, job_fit, profile_cv
from ultron.infra import home
from ultron.infra.fs import atomic_write_text
from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.board_map import map_rows
from ultron.toolkit.find_reading import Reading, checked
from ultron.toolkit.index_batch import ranked_listings
from ultron.toolkit.inspect import run_context
from ultron.toolkit.live_boards import LiveBoards
from ultron.toolkit.shortlist import save_shortlist

DEFAULT_LIMIT = 240
MAX_LIMIT = 400
MAX_YEARS = 15  # a larger number is about the employer ("over 19 years of experience")
TABLE_FILE = "find.json"
RANKED_FILE = "find-ranked.json"
COLUMNS = "n|title|company|place|years|pay|notes"
FIT_COLUMNS = "n|title|company|place|years|pay|cv fit|notes"
_TITLE, _COMPANY, _PLACE, _NOTE, _FIT = 90, 32, 48, 90, 110
_HAS, _LACKS = 4, 3  # skills named per line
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


def _line(number: int, dossier: dict, body: str, *, known: set[str], remote: bool, family: bool,
          fit: str | None = None) -> str:
    years = int(max_experience_years(body.lower()) or 0)
    pay = str(dossier.get("salary") or "")
    if pay.startswith("USD") and not _US_DOLLARS.search(body):
        pay = pay.removeprefix("USD ") + " (currency not stated)"  # a bare "$" is also the sign of pesos
    return "|".join((str(number), _cell(dossier["title"], _TITLE), _cell(dossier["company"], _COMPANY),
                     _cell(dossier.get("location"), _PLACE), f"{years}+" if 0 < years <= MAX_YEARS else "",
                     _cell(pay, 44), *([] if fit is None else [fit]), _note(dossier, body, known=known, remote=remote, family=family)))


def _fit_cell(fit: JobFit | None) -> str:
    """The comparison with the CV in few words: "72 SQL, dbt; lacks Looker; 2 years short"."""
    if fit is None:
        return ""
    lacks = f"lacks {', '.join(fit.lacks[:_LACKS])}" if fit.lacks else ""
    short = f"{fit.years_short} year{'s' * (fit.years_short > 1)} short" if fit.years_short else ""
    return _cell("; ".join(filter(None, (f"{fit.score} {', '.join(fit.has[:_HAS])}".strip(), lacks, short))), _FIT)


def _ordered(dossiers: list[dict], fits: dict[str, JobFit | None], texts: dict[str, str], known: set[str]) -> list[dict]:
    """The dossiers with the CV's best fits first and those in a language outside ``known`` last.

    Postings without a comparison keep their place: nothing is known against them.
    """
    slots = [index for index, dossier in enumerate(dossiers) if fits.get(dossier["id"])]
    ranked = sorted((dossiers[index] for index in slots), key=lambda dossier: -fits[dossier["id"]].score)
    placed = list(dossiers)
    for index, dossier in zip(slots, ranked, strict=True):
        placed[index] = dossier
    return sorted(placed, key=lambda dossier: (written_language(texts.get(dossier["id"], "")) or "") not in {"", *known})


@dataclass(frozen=True, slots=True)
class _Candidates:
    """The map's answer to a profile: what to open, in order, and the places its postings are in."""

    status: dict
    ranked: list[dict]
    rows: list[dict]


def _candidates(profile_slug: str, profile: dict, *, new_only: bool, again: bool) -> _Candidates:
    """The profile's postings in the map. ``again`` continues the last table with the same list, so no line repeats
    and the map is not searched twice."""
    path = _table_path(profile_slug).with_name(RANKED_FILE)
    key = hashlib.sha256(json.dumps([profile, new_only], sort_keys=True, default=str).encode()).hexdigest()
    if again:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["key"] == key:
                return _Candidates(saved["status"], saved["ranked"], saved["rows"])
        except (OSError, ValueError, KeyError, TypeError):
            pass  # searched again below
    status, rows = map_rows(profile)
    ranked = ranked_listings(profile_slug, profile, rows, new_only=new_only)
    places = [{"location": place} for place in dict.fromkeys(str(row.get("location") or "") for row in rows)]
    atomic_write_text(path, json.dumps({"key": key, "status": status, "ranked": ranked, "rows": places}, default=str))
    return _Candidates(status, ranked, places)


def find_postings(profile_slug: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0, new_only: bool = True,
                  preset: str = presets.DEFAULT_PRESET, vendor_budget: VendorBudget | None = None) -> Iterator[str]:
    """The table of postings from ``offset`` on, in pieces of text: a header, lines as they are ready, and the counts.

    Every line given out can be saved by its number, also when the search is stopped before the end.
    """
    path = _table_path(profile_slug)
    table = _table_rows(profile_slug) if offset else []
    run = run_context(profile_slug, preset)
    profile = run["profile_snapshot"]
    path.parent.mkdir(parents=True, exist_ok=True)
    candidates = _candidates(profile_slug, profile, new_only=new_only, again=bool(offset))
    chosen = candidates.ranked[offset:offset + limit]
    facts, cv = profile_cv(profile)
    known = _known_languages(profile)
    remote = is_remote_required(profile.get("criteria"))
    in_family = family_titles(profile)
    source = " ".join(f"{key}={value}" for key, value in candidates.status.items())
    yield "\n".join((f"source: {SOURCE_ID} {source} cv={cv}",
                     f"candidates: {len(candidates.ranked)}; opening {offset + 1}-{offset + len(chosen)}",
                     FIT_COLUMNS if facts else COLUMNS))
    reading = Reading(run, chosen, {row["id"] for row in table}, new_only=new_only)
    atomic_write_text(path, json.dumps(table))
    for part in reading.parts(LiveBoards(profile, candidates.rows, [dossier["url"] for dossier in chosen]), vendor_budget):
        fits = {key: job_fit(facts, text) for key, text in part.texts.items()} if facts else {}
        lines = []
        for dossier in _ordered(part.found, fits, part.texts, known):
            fit = fits.get(dossier["id"])
            table.append({"id": dossier["id"], "read": checked(dossier), **({"has": fit.has[:_HAS]} if fit and fit.has else {})})
            lines.append(_line(len(table), dossier, part.texts.get(dossier["id"], ""), known=known, remote=remote,
                               family=in_family(dossier["title"]), fit=_fit_cell(fit) if facts else None))
        atomic_write_text(path, json.dumps(table))
        if lines:
            yield "\n".join(lines)
    end = offset + len(chosen)
    outcome = ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in reading.counts.items())
    yield f"done: {outcome}\n" + (f"next: --offset {end}" if end < len(candidates.ranked) else "next: none")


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
    fit = {"fit_signals": line["has"]} if line.get("has") else {}
    unread = {} if line["read"] else {"eligibility": "unknown", "fit_signals": [NOT_CHECKED]}
    return {"id": line["id"], **judgment, **fit, **unread}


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
