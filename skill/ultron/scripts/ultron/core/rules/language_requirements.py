"""Identify explicit workplace language requirements in posting text."""

from __future__ import annotations

import re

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
# A requirements line that describes the hire ("You are fluent in English and German (written and spoken)"). It is
# not a hard requirement for a confirmed language list ("You are fluent in German" may sit under "nice to have"),
# but it leaves open whether a profile that names no languages may apply.
_DESCRIBED = re.compile(
    r"(?:you are|you're) " + _PROFICIENCY + _LIST + _LEVEL + r"(?: \(written and spoken\))?"
)
_MAX_BODY_CHARS = 30_000  # Match the posting extractor limit, including direct ATS dossiers.
_SEPARATORS = re.compile(r"[.;!?\n\u2022]+")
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
    patterns = (_REQUIREMENT, _DESCRIBED) if described else (_REQUIREMENT,)
    clauses = _SEPARATORS.split(body[:_MAX_BODY_CHARS].casefold())
    if len(body) > _MAX_BODY_CHARS:
        clauses.pop()  # A truncated clause can omit a qualification such as "for one team only".
    for part in clauses:
        clause = " ".join(part.strip(" \t-\u2013*").split())
        for pattern in patterns:
            match = pattern.fullmatch(clause.removesuffix(","))
            if match and _excludes(match, known):
                return True
    return False


def _excludes(match: re.Match[str], known: set[str]) -> bool:
    languages = match["languages"] or match["fluent"] or match["required"] or match["suffix"]
    requested = {_LANGUAGE_CODES[name] for name in re.findall(_NAMES, languages)}
    if _DISJUNCTION.search(languages):
        # A mixed AND/OR list has ambiguous grouping.
        return " and " not in languages and not requested & known
    return bool(requested - known)
