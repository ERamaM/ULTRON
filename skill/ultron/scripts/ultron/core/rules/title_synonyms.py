"""Bidirectional title-synonym expansion for role focus terms."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from functools import lru_cache

# Generic groups only; family-specific groups come from the active vocabulary pack
# (``VocabularyPack.title_synonym_groups``).
TITLE_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("data scientist", "cientifico de datos"),
    ("data engineer", "ingeniero de datos"),
    ("data analyst", "analista de datos", "analista de dados"),
    ("software engineer", "software developer", "ingeniero de software", "desarrollador de software"),
    (
        "materials engineer", "materials and processes engineer", "materials and process engineer",
        "materials & processes engineer",
        "materials process engineer", "ingeniero de materiales", "ingeniera de materiales",
    ),
    (
        "process engineer", "process engineering", "ingeniero de procesos", "ingeniera de procesos",
        "ingenieria de procesos", "ingeniero de proceso", "ingeniera de proceso",
        "ing. de proceso", "ing. de procesos",
    ),
    ("manufacturing engineer", "ingeniero de fabricacion", "ingeniera de fabricacion"),
    # The top finance role goes by many names (campaign C27: "Finance Director", "Chief Financial Officer" and
    # "Head of Strategic Finance" failed the role match of a profile listing "head of finance").
    (
        "head of finance", "head of strategic finance", "finance director", "director of finance",
        "chief financial officer", "cfo", "vp finance", "vp of finance", "vice president of finance",
        "director financiero", "directora financiera", "responsable financiero", "responsable financiera",
    ),
)

# Words that titles use interchangeably as a modifier before another word ("Financial Director" for "Finance
# Director", live A/B 2026-12-09). Only that position varies: "head of finance" never becomes "head of financial".
TITLE_WORD_VARIANTS: tuple[tuple[str, ...], ...] = (
    ("finance", "financial"),
)
_WORD_VARIANTS = {word: tuple(w for w in group if w != word) for group in TITLE_WORD_VARIANTS for word in group}


def modifier_variants(term: str) -> list[str]:
    """``term`` with each modifier word of ``TITLE_WORD_VARIANTS`` swapped for its variants (one word at a time)."""
    words = term.split()
    variants: list[str] = []
    for index, word in enumerate(words[:-1]):
        for alternative in _WORD_VARIANTS.get(word, ()):
            variants.append(" ".join((*words[:index], alternative, *words[index + 1:])))
    return variants


# Spanish titles put the level between the role noun and its field ("Ingeniero Senior de Machine Learning").
# Dropping only that word lets the plain form ("ingeniero de machine learning") match; the level itself is
# still read from the original title by the seniority checks. Junior levels are deliberately not moved:
# those titles keep failing the role match early, exactly as before.
_SPANISH_LEVEL_BEFORE_FIELD_RE = re.compile(
    r"\b(ingenier[oa]|cientific[oa]|desarrollador(?:a)?|arquitect[oa]|investigador(?:a)?|analista|especialista)"
    r"\s+(?:senior|sr\.?|principal|lead|staff)\s+(?=de\b)"
)


# Appended feminine endings after a consonant: "desarrollador/a", "programador(a)", "développeur/se",
# "développeur/euse", "développeur(se)" (campaign E15: "Desarrollador/a Backend Java Junior" failed the role match).
_GENDER_ENDING_RE = re.compile(r"(?<=[a-z]{3})(?:/(?:as|a|ras|ra|euse|se|e|rice|ice)|\((?:as|a|euse|se|e)\))(?![a-z])")


# One spelling for the compounds titles write three ways ("Full-Stack", "FullStack", "Full Stack"; campaign C15
# discarded "Junior Full-Stack Engineer" for a profile listing "full stack engineer").
_COMPOUND_SPELLINGS_RE = re.compile(r"\b(full|back|front)(?:-|\s)?(stack|end)\b")


def _join_compound(match: re.Match[str]) -> str:
    first, second = match[1], match[2]
    return f"{first} {second}" if second == "stack" else f"{first}{second}"


def unify_compound_spellings(text: str) -> str:
    """Write "full-stack"/"fullstack", "back-end"/"back end", "front-end" one way, for titles and bodies alike."""
    return _COMPOUND_SPELLINGS_RE.sub(_join_compound, text)


@lru_cache(maxsize=32_768)  # one search scores thousands of titles against the same role terms
def normalize_role_title(title: str) -> str:
    """Normalize dash separators, compound spellings, Spanish and French gender alternatives and level word order."""
    normalized = re.sub(r"(?<=\w)(o/a|a/o)\b", lambda match: match[0][0], _normalize_term(title))
    normalized = unify_compound_spellings(normalized)
    normalized = _GENDER_ENDING_RE.sub("", normalized)
    normalized = _SPANISH_LEVEL_BEFORE_FIELD_RE.sub(r"\1 ", normalized)
    return normalize_title_separators(normalized).strip()


_SHORT = 200
_HORIZONTAL_WS = frozenset((" ", "\t"))
_TITLE_DASHES = frozenset("-\u2013\u2014")


def _skip_hws(text: str, start: int) -> int:
    end = start
    length = len(text)
    while end < length and text[end] in _HORIZONTAL_WS:
        end += 1
    return end


def normalize_title_separators(title: str) -> str:
    """Replace space-delimited dash separators with a single space in linear time."""
    # Titles and terms come back thousands of times in one search; whole posting texts must not stay in memory.
    return _short_separators(title) if len(title) <= _SHORT else _separators(title)


@lru_cache(maxsize=32_768)
def _short_separators(title: str) -> str:
    return _separators(title)


def _separators(title: str) -> str:
    out: list[str] = []
    i = 0
    length = len(title)
    while i < length:
        ch = title[i]
        if ch in _HORIZONTAL_WS:
            ws_end = _skip_hws(title, i + 1)
            if ws_end < length and title[ws_end] in _TITLE_DASHES:
                out.append(" ")
                i = _skip_hws(title, ws_end + 1)
            else:
                out.append(title[i:ws_end])
                i = ws_end
        elif ch in _TITLE_DASHES and i + 1 < length and title[i + 1] in _HORIZONTAL_WS:
            out.append(" ")
            i = _skip_hws(title, i + 2)
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _normalize_term(term: str) -> str:
    folded = unicodedata.normalize("NFKD", str(term or ""))
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).strip().lower()


def expand_role_terms(
    terms: Iterable[str] | None, *, extra_groups: Sequence[Sequence[str]] = ()
) -> list[str]:
    """Expand focus terms with known synonyms (generic plus ``extra_groups``), preserving order."""
    return list(_expanded(tuple(str(term) for term in terms or ()), tuple(tuple(group) for group in extra_groups)))


@lru_cache(maxsize=256)
def _expanded(terms: tuple[str, ...], extra_groups: tuple[tuple[str, ...], ...]) -> tuple[str, ...]:
    groups = tuple(tuple(normalize_role_title(member) for member in group)
                   for group in (*TITLE_SYNONYM_GROUPS, *extra_groups))
    expanded: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        low = normalize_role_title(term)
        if low and low not in seen:
            seen.add(low)
            expanded.append(low)

    for term in terms:
        low = normalize_role_title(term)
        _add(low)
        for group in groups:
            if low in group:
                for synonym in group:
                    _add(synonym)
    for term in expanded[:]:  # a snapshot: variants are appended while iterating
        for variant in modifier_variants(term):
            _add(variant)
    return tuple(expanded)
