"""How well a CV covers what one posting asks for: the skills it shares, those it lacks and the years it is short of.

The CV and the profile's own skills give what the candidate has. A posting is compared by the words both sides use, so a
result is a reason to read a posting sooner or later, never a reason to reject it. Nothing leaves the machine.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from math import exp
from pathlib import Path
from typing import Any

from ultron.core.rules.seniority_levels import max_experience_years
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.cv import extract
from ultron.cv.ats_requirements import classify_requirements
from ultron.cv.ats_target import KNOWN_SKILL_TERMS
from ultron.cv.experience import analyze_experience, parse_date_ranges_from_lines, split_sections

MAX_SKILLS = 120
MAX_YEARS_ASKED = 15  # a larger number is about the employer ("over 19 years of experience")
RECENT_MONTHS = 36
_MIN_TEXT = 200
_WEIGHTS = {"required": 3.0, "unspecified": 2.0, "preferred": 1.0}
_OLD_SKILL = 0.7  # a skill the recent jobs do not name counts less
_PRIOR = 4.0  # a posting that names few skills stays near the middle instead of scoring 0 or 100
# Everyday words in lower case ("excel in your role", "the rest"): only their capitalized spelling names the skill.
_CASED = frozenset({"Excel", "REST", "Go", "React", "Spark", "Scala", "Rust", "Flask", "Looker", "RAG", "Agile", "SAP"})
_ITEM_BREAK = re.compile(r"[,;|•·\n\t()]| [-/] |:")


@dataclass(frozen=True, slots=True)
class CvFacts:
    """What the candidate brings: skills in the order found, those of recent jobs, and years of work."""

    skills: tuple[str, ...]
    recent: frozenset[str]
    years: float


@dataclass(frozen=True, slots=True)
class JobFit:
    """The comparison with one posting. ``score`` (0-100) orders postings of one search and means nothing alone."""

    score: int
    has: tuple[str, ...]
    lacks: tuple[str, ...]
    years_short: int = 0


def _terms(values: object) -> list[str]:
    return [value.strip() for value in values if isinstance(value, str) and value.strip()] if isinstance(values, list) else []


def _profile_skills(profile: Mapping[str, Any]) -> list[str]:
    templates = profile.get("query_templates") or {}
    return [*_terms((profile.get("criteria") or {}).get("specialties")), *_terms(templates.get("technologies")),
            *_terms(templates.get("specialties"))]


def _named(text: str, terms: Iterable[str]) -> list[str]:
    """The ``terms`` that ``text`` names, each once, without everyday words that only look like a skill."""
    return [term for term in find_terms(text, terms)
            if term not in _CASED or re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text)]


def _listed_skills(lines: Iterable[str]) -> list[str]:
    """The short items of a CV's skills section."""
    items = (" ".join(item.split()).strip(" .*-") for item in _ITEM_BREAK.split("\n".join(lines)))
    return [item for item in items if 2 <= len(item) <= 40 and len(item.split()) <= 4]


def _recent_text(lines: list[str], today: date) -> str:
    """The lines of the jobs held in the last ``RECENT_MONTHS``."""
    entries = sorted(parse_date_ranges_from_lines(lines, as_of=today), key=lambda entry: entry.heading_line_index)
    now = today.year * 12 + today.month - 1
    parts = []
    for position, entry in enumerate(entries):
        end = entries[position + 1].heading_line_index if position + 1 < len(entries) else None
        if now - entry.end_index <= RECENT_MONTHS:
            parts.extend(lines[entry.heading_line_index:end])
    return "\n".join(parts)


def cv_facts(text: str, profile: Mapping[str, Any], *, today: date | None = None) -> CvFacts:
    """The facts of a CV's ``text`` that postings are compared with. The profile's skills count as the candidate's."""
    today = today or datetime.now(UTC).date()
    sections, _headings = split_sections(text)
    candidates = [*_profile_skills(profile), *_named(text, KNOWN_SKILL_TERMS), *_listed_skills(sections.get("skills", ()))]
    skills: dict[str, str] = {}
    for term in candidates:
        skills.setdefault(normalize_text(term), term)
    chosen = tuple(skills.values())[:MAX_SKILLS]
    recent = _recent_text(sections.get("experience", []), today)
    experience = analyze_experience(text, profile=dict(profile), as_of=today)
    return CvFacts(chosen, frozenset(find_terms(recent, chosen)) if recent else frozenset(chosen),
                   float(experience["total_years"] or 0.0))


def profile_cv(profile: Mapping[str, Any]) -> tuple[CvFacts | None, str]:
    """``(facts, status)`` of the CV the profile was made from: ``used``, ``none`` or why it could not be read."""
    source = profile.get("source_cv")
    if not source:
        return None, "none"
    path = Path(str(source))
    if not path.is_file():
        return None, "not_found"
    try:
        return cv_facts(extract.extract_cv(path).text, profile), "used"
    except extract.CvExtractionError as exc:
        return None, exc.code
    except OSError:
        return None, "unreadable"


def job_fit(facts: CvFacts, text: str) -> JobFit | None:
    """The fit of ``facts`` with a posting's ``text``, or ``None`` when the text says too little to compare."""
    if len(text) < _MIN_TEXT:
        return None
    owned = {normalize_text(skill) for skill in facts.skills}
    # One spelling per skill, the candidate's first: "sql" and "SQL" are the same one.
    vocabulary = (*facts.skills, *(term for term in KNOWN_SKILL_TERMS if normalize_text(term) not in owned))
    named = _named(text, vocabulary)
    weights: dict[str, float] = {}
    alternatives: list[tuple[str, ...]] = []
    single: set[str] = set()  # asked for on their own somewhere
    for group in classify_requirements(text, named):
        terms = tuple(group["alternatives"])
        if len(terms) > 1:
            alternatives.append(terms)
        else:
            single.update(terms)
        for term in terms:
            weights[term] = max(weights.get(term, 0.0), _WEIGHTS[group["category"]])
    has = [term for term in named if normalize_text(term) in owned]
    # "Power BI or Tableau": either of them is enough.
    covered = {term for terms in alternatives if set(terms) & set(has) for term in terms} - single
    lacks = [term for term in named if normalize_text(term) not in owned and term not in covered]
    gained = sum(weights.get(term, 2.0) * (1.0 if term in facts.recent else _OLD_SKILL) for term in has)
    asked = sum(weights.get(term, 2.0) for term in (*has, *lacks))
    years = max_experience_years(text.lower()) or 0.0
    short = max(0, int(years - facts.years)) if facts.years and years <= MAX_YEARS_ASKED else 0
    coverage = (gained + _PRIOR / 2) / (asked + _PRIOR)
    score = 100 * (0.6 * coverage + 0.4 * (1 - exp(-gained / 8))) * max(0.5, 1 - 0.1 * short)

    def heaviest(terms: list[str]) -> tuple[str, ...]:
        return tuple(sorted(terms, key=lambda term: -weights.get(term, 2.0)))

    return JobFit(round(score), heaviest(has), heaviest(lacks), short)
