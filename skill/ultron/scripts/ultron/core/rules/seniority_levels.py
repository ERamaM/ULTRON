"""Seniority levels read from experience requirements and level words, for senior and junior profiles."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.hard_filters_data import HIGH_SENIORITY_IC_TERMS, SENIOR_REQUIRED_TERMS
from ultron.core.rules.term_matching import find_terms

# A stated experience requirement: "3+ years", "3-5 years", "4 years", "2 to 4 años".
_YEARS_REQUIREMENT_RE = re.compile(
    r"(?<![\d\-–—])\b(\d{1,2})\s?(?:(\+)|\s?(?:-|–|—|to|a)\s?(\d{1,2}))?\+?\s+(?:years?|a[ñn]os)\b"
)


def asks_only_mid_level_years(text: str) -> bool:
    """True when every experience requirement in ``text`` is below senior level and there is at least one.

    Campaign E14: untitled "Data Engineer" and "Analytics Engineer" postings asking "3+ years" or "3-5 years" were
    shown as seniority-ambiguous to a senior profile because their bodies say "ownership" or "architecture"; 8 of
    the 18 unsure rows were such mid-level roles. "N years" or "N+ years" is mid-level up to 4, and a range is
    mid-level when it starts at 3 or less and ends at 6 or less.
    """
    found = False
    for match in _YEARS_REQUIREMENT_RE.finditer(text):
        low = int(match.group(1))
        high = int(match.group(3)) if match.group(3) else None
        if low == 0 or (high is not None and high <= low):
            continue  # not a requirement ("0 years", a malformed range)
        if (high is None and low >= 5) or (high is not None and (low > 3 or high > 6)):
            return False  # any senior-level count keeps the posting ambiguous, even out of context
        # A mid-level count settles nothing unless it is about experience ("founded 3 years ago" is not).
        found = found or _is_experience_context(text, match)
    return found


_EXPERIENCE_AFTER_RE = re.compile(r"\b(?:experience|exp|experiencia|professional|hands-on|working)\b")
_EXPERIENCE_BEFORE_RE = re.compile(r"\b(?:experience|experiencia)\b")


def _is_experience_context(text: str, match: re.Match[str]) -> bool:
    return bool(_EXPERIENCE_AFTER_RE.search(text, match.end(), match.end() + 40)
                or _EXPERIENCE_BEFORE_RE.search(text, max(0, match.start() - 30), match.start()))


def max_experience_years(text: str) -> int | None:
    """The highest lower bound of the experience requirements in ``text`` ("3-5 years of experience" gives 3)."""
    found = [int(match.group(1)) for match in _YEARS_REQUIREMENT_RE.finditer(text)
             if int(match.group(1)) > 0 and _is_experience_context(text, match)]
    return max(found) if found else None


# Experienced and mid levels, in several languages, never junior: "Développeur Java confirmé", "Développeur/euse
# Expérimenté/e", "Développeur Expert", "Intermediate Backend Engineer", "Software Engineer Spec III" (campaign E15).
EXPERIENCED_LEVEL_TERMS = ("expert", "experto", "experta", "esperto", "confirme", "confirmee", "experimente",
                           "experimentee", "experimentado", "experimentada", "erfahren", "erfahrene", "erfahrener",
                           "ervaren", "sénior", "senior", "intermediate", "mid level", "mid-level", "advanced", "ii",
                           "iii", "iv")

# Level words of a profile that looks for early-career roles.
JUNIOR_LEVEL_TERMS = ("junior", "jr", "graduate", "new grad", "entry level", "entry-level", "early career", "trainee")


def targets_junior_level(preferred_terms: Iterable[str]) -> bool:
    """True when the profile's preferred seniority terms name only early-career levels.

    A profile that also wants senior or mid levels ("junior, senior") keeps the experience-based ambiguity.
    """
    text = " | ".join(preferred_terms)
    other_levels = (*SENIOR_REQUIRED_TERMS, *HIGH_SENIORITY_IC_TERMS, *EXPERIENCED_LEVEL_TERMS)
    return bool(find_terms(text, JUNIOR_LEVEL_TERMS)) and not find_terms(text, other_levels)


def junior_level_unsure(title: str, body: str, preferred: Iterable[str], excluded: Iterable[str]) -> bool:
    """For a junior profile, a title that names no level and a body that asks under 2 years leaves the level open.

    Campaign E15: "Python Developer (Madrid)" and "Java Developer (Remoto)" were discarded as not junior because
    their titles carry no level word, although nothing in them asks for experience. The judge rated postings that
    ask 2 years or more as not junior.
    """
    level_words = (*preferred, *excluded, *SENIOR_REQUIRED_TERMS, *HIGH_SENIORITY_IC_TERMS, *EXPERIENCED_LEVEL_TERMS)
    if find_terms(title, level_words):
        return False
    years = max_experience_years(f"{title} {body}".lower())
    return years is None or years < 2
