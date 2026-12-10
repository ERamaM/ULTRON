"""Identify explicit workplace language requirements in posting text."""

from __future__ import annotations

import re

from ultron.core.rules.seniority_levels import OPTIONAL_TERMS
from ultron.core.rules.term_matching import find_terms

_LANGUAGE_CODES = {
    "arabic": "ar", "catalan": "ca", "chinese": "zh", "czech": "cs", "danish": "da",
    "dutch": "nl", "english": "en", "finnish": "fi", "french": "fr", "german": "de",
    "greek": "el", "hebrew": "he", "hindi": "hi", "hungarian": "hu", "indonesian": "id",
    "italian": "it", "japanese": "ja", "korean": "ko", "mandarin": "zh", "norwegian": "no",
    "polish": "pl", "portuguese": "pt", "romanian": "ro", "russian": "ru", "spanish": "es",
    "swedish": "sv", "thai": "th", "turkish": "tr", "ukrainian": "uk", "vietnamese": "vi",
}
_NAMES = "|".join(sorted(_LANGUAGE_CODES))
_LIST = r"(?P<languages>(?:" + _NAMES + r")(?:(?:,| and| or|/) *(?:" + _NAMES + r")){0,5})"
_LEVEL = r"(?: *(?:\([abc][12]\)|[abc][12]))?"
_SUFFIX = r"(?:(?: is| are)? (?:required|mandatory|essential|a must))"
_PROFICIENCY = r"(?:fluent (?:in )?|fluency in |proficien(?:t|cy) in |native(?:-level)? )"
_REQUIREMENT = re.compile(
    r"(?:you must be " + _PROFICIENCY + _LIST + _LEVEL
    + r"(?: \(written and spoken\))?" + _SUFFIX + r"?|"
    + _PROFICIENCY + _LIST.replace("languages>", "fluent>") + _LEVEL + _SUFFIX + r"|"
    + r"(?:you must speak |required languages?: )" + _LIST.replace("languages>", "required>")
    + _LEVEL + r"|" + _LIST.replace("languages>", "suffix>") + _LEVEL + _SUFFIX + r")"
)
# A requirements line that describes the hire ("You are fluent in English and German (written and spoken)"), or a
# bare requirements bullet ("Fluent in French, English", A/B session ab-fin6). It is not a hard requirement for a
# confirmed language list ("You are fluent in German" may sit under "nice to have"), but it leaves open whether a
# profile that names no languages may apply. Under an optional section heading ("Nice to have:", "Preferred:") it
# counts as nothing (Codex review of #260).
_DESCRIBED = re.compile(
    r"(?:(?:you are|you're) )?" + _PROFICIENCY + _LIST + _LEVEL + r"(?: \(written and spoken\))?"
)
_MAX_BODY_CHARS = 30_000  # Match the posting extractor limit, including direct ATS dossiers.
_SEPARATORS = re.compile(r"[.;!?\u2022]+")
_HEADING_CHARS = " \t\r#*_-\u2013\u2022"
_DISJUNCTION = re.compile(r"\bor\b|/")


def valid_spoken_languages(value: object) -> bool:
    """Check that the value is a nonempty list of two-letter language codes."""
    return isinstance(value, list) and bool(value) and all(
        isinstance(code, str) and len(code) == 2 and code.isascii() and code.islower() and code.isalpha()
        for code in value
    )


def has_required_language_conflict(body: str, spoken_languages: object) -> bool:
    """Check explicit mandatory language clauses against a confirmed profile list."""
    if not valid_spoken_languages(spoken_languages):
        return False
    return requires_other_language(body, set(spoken_languages))


def requires_other_language(body: str, known: set[str], *, described: bool = False) -> bool:
    """Whether a mandatory language clause of ``body`` asks for a language outside ``known`` (two-letter codes).

    ``described`` also counts a clause describing the hire as fluent ("You are fluent in German").
    """
    return bool(other_required_languages(body, known, described=described))


def other_required_languages(body: str, known: set[str], *, described: bool = False) -> list[str]:
    """The languages outside ``known`` that mandatory language clauses of ``body`` ask for, by name, in order.

    ``described`` as in ``requires_other_language``; empty when no clause asks for a language outside ``known``.
    """
    found: dict[str, None] = {}
    for part, optional in _clauses(body):
        clause = " ".join(part.strip(" \t-–*").split()).removesuffix(",")
        patterns = (_REQUIREMENT,) if optional or not described else (_REQUIREMENT, _DESCRIBED)
        for pattern in patterns:
            if match := pattern.fullmatch(clause):
                found.update(dict.fromkeys(_excluded(match, known)))
    return list(found)


def _clauses(body: str) -> list[tuple[str, bool]]:
    """Split ``body`` into casefolded clauses, each with whether it sits under an optional section heading."""
    clauses: list[tuple[str, bool]] = []
    optional = False
    for line in body[:_MAX_BODY_CHARS].casefold().split("\n"):
        heading = _heading(line)
        if heading is not None:
            optional = bool(find_terms(heading, OPTIONAL_TERMS))
        clauses.extend((part, optional) for part in _SEPARATORS.split(line))
    if len(body) > _MAX_BODY_CHARS:
        clauses.pop()  # A truncated clause can omit a qualification such as "for one team only".
    return clauses


def _heading(line: str) -> str | None:
    """The text of a section heading line ("Nice to have:", "## Preferred"), or ``None`` for any other line."""
    text = line.strip(_HEADING_CHARS)
    if text.endswith(":"):
        return text.removesuffix(":")
    return text if line.lstrip().startswith("#") else None


def _excluded(match: re.Match[str], known: set[str]) -> list[str]:
    languages = match["languages"] or match["fluent"] or match["required"] or match["suffix"]
    names = list(dict.fromkeys(re.findall(_NAMES, languages)))
    requested = {_LANGUAGE_CODES[name] for name in names}
    if _DISJUNCTION.search(languages):
        # A mixed AND/OR list has ambiguous grouping.
        return names if " and " not in languages and not requested & known else []
    return [name for name in names if _LANGUAGE_CODES[name] not in known]


def language_note(languages: list[str]) -> str:
    """The note of a posting that requires ``languages`` (names) from a profile that names no spoken languages."""
    return f"requires {' and '.join(name.title() for name in languages)}; profile languages unknown"
