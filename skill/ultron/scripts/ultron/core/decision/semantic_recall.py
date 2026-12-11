"""Local lexical-semantic recall: scores role-family discards whose titles still read as the profile's family.

The role match needs a profile term or one of its listed synonyms in the title, so "Senior Accountant" or
"Strategic Finance Partner" fail a profile that lists "accounting manager" and "finance business partner". This
scorer reads those titles against the words of the profile's own role terms (``RoleTitleSignal``): exact words,
suffixed forms that share a long prefix ("accountant" and "accounting"), weighted by how rare each title word is
among the run's titles (BM25 inverse document frequency), and the profile's terms named in the first lines of the
description. It runs offline, needs no model and holds no vocabulary of its own: every word comes from the profile.
It only scores; ``stages.filter`` decides which discards it sends to the agent.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ultron.core.decision.ambiguity import RoleTitleSignal, criteria_strings
from ultron.core.models import COMPANY_NOT_FOUND
from ultron.core.rules.lead_titles import recombines_lead_and_field
from ultron.core.rules.role_matching import role_family_nouns, role_title_without_levels
from ultron.core.rules.term_matching import contains_term, find_terms, normalize_text

# Title and description characters read: page fields are not capped at extraction, and a description often opens
# with a long company introduction before the role.
TITLE_CHARS = 300
BODY_CHARS = 6000
# Weight of a title word that matches a core word of the profile's role terms (shared by two or more of them) and
# of one that matches another of their words ("accounting" in "accounting manager").
CORE_WEIGHT = 1.0
RELATED_WEIGHT = 0.6
# A title holding only related words needs this many distinct profile terms in its description: "Senior Account
# Executive" shares "account" with "accounting manager", and only the description tells the two apart. A title that
# puts the field of one profile term under the lead of another ("Head of Accounting" for "head of finance" and
# "accounting manager", ``recombines_lead_and_field``) needs none.
MIN_BODY_TERMS_FOR_RELATED = 2
# Share of the title's words a core match must cover alone. Plain coverage, not weighted by rarity: a run's titles
# were already searched for the family, so its own words are common there.
MIN_CORE_COVERAGE = 0.3
# Description terms that count towards the score, at most.
BODY_TERMS_CAP = 4
TITLE_SHARE = 0.65
# Two words of at least this many characters match when they share a prefix of at least this length and this share
# of the shorter word ("finance"/"financial", "controlling"/"controller", "financiero"/"financial").
_PREFIX_MIN_CHARS = 5
_PREFIX_MIN_SHARE = 0.7
_WORD_RE = re.compile(r"\w+")
_DIGITS_RE = re.compile(r"\d+")
_TITLE_SOURCES = ("role_focus_terms", "target_titles")
_EXCLUSION_SOURCES = ("excluded_titles", "exclude_terms", "exclusion_terms")


@dataclass(frozen=True, slots=True)
class RecallMatch:
    """Why a title reads as the profile's family: its score, matched title words and description terms."""

    score: float
    title_words: tuple[str, ...]
    body_terms: tuple[str, ...]
    bare_role: bool = False

    def reason(self) -> str:
        """One line for the agent: the title words and description terms that matched."""
        words = ", ".join(self.title_words)
        text = (f"the profile lists {words} as an ambiguous role title" if self.bare_role
                else f"title words {words} match the profile's role terms")
        if self.body_terms:
            text += f"; the description names {', '.join(self.body_terms)}"
        return text


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(normalize_text(text))


def words_match(word: str, other: str) -> bool:
    """``word`` and ``other`` are one word or suffixed forms of one stem (a long shared prefix)."""
    if word == other:
        return True
    shorter = min(len(word), len(other))
    if shorter < _PREFIX_MIN_CHARS:
        return False
    shared = 0
    for left, right in zip(word, other, strict=False):
        if left != right:
            break
        shared += 1
    return shared >= _PREFIX_MIN_CHARS and shared >= _PREFIX_MIN_SHARE * shorter


class SemanticRecall:
    """Scores titles against a profile's role terms, with word rarity taken from the run's own titles."""

    def __init__(self, criteria: Mapping[str, Any] | None, titles: Iterable[str] = ()) -> None:
        criteria = criteria if isinstance(criteria, Mapping) else {}
        self.signal = RoleTitleSignal.from_criteria(criteria)
        self.role_terms = tuple(criteria_strings(criteria, _TITLE_SOURCES))
        nouns = role_family_nouns(self.role_terms)
        self.nouns = frozenset(normalize_text(noun) for noun in nouns)
        self.ambiguous_nouns = self.nouns.intersection(
            normalize_text(term.strip()) for term in criteria_strings(criteria, ("role_ambiguity_terms",))
        )
        self.body_signals = tuple(dict.fromkeys(
            " ".join(normalize_text(term).split()) for term in criteria_strings(criteria, ("role_signal_terms",))
        ))
        seniority = criteria.get("seniority") if isinstance(criteria.get("seniority"), Mapping) else {}
        self.exclusions = tuple(criteria_strings(criteria, _EXCLUSION_SOURCES)
                                + criteria_strings(seniority, ("excluded_terms",)))
        frequencies: Counter[str] = Counter()
        count = 0
        for title in titles:
            count += 1
            frequencies.update(set(self._title_words(title)))
        self._documents = count
        self._frequencies = frequencies

    @property
    def configured(self) -> bool:
        """Whether the profile gave any role words to score titles by."""
        return bool(self.signal.words or self.signal.related)

    def _title_words(self, title: str) -> list[str]:
        ignored = self.signal.ignored
        return [word for word in _words(title[:TITLE_CHARS])
                if len(word) >= 2 and not word.isdigit() and word not in ignored]

    def _idf(self, word: str) -> float:
        frequency = self._frequencies.get(word, 0)
        return math.log1p((self._documents - frequency + 0.5) / (frequency + 0.5))

    def _same_role_noun(self, title: str) -> bool:
        """Whether the title's role noun is one of the profile's or a word of its role terms.

        "Senior Data Engineer" holds the word "data" of a data-analyst profile, but its role noun "engineer" is
        another family's; "Strategic Finance Partner" ends in the noun of "finance business partner".
        """
        heads = role_family_nouns([_DIGITS_RE.sub(" ", normalize_text(title[:TITLE_CHARS]))])
        return not heads or any(head in self.nouns or self._weight(head) for head in heads)

    def _weight(self, word: str) -> float:
        if any(words_match(word, core) for core in self.signal.words):
            return CORE_WEIGHT
        if any(words_match(word, related) for related in self.signal.related):
            return RELATED_WEIGHT
        return 0.0

    def match(self, title: str, body: str = "", *, company: str = "") -> RecallMatch | None:
        """Return title-led role evidence or an explicit ambiguous title corroborated by the description."""
        if not self.configured or find_terms(title[:TITLE_CHARS], self.exclusions):
            return None
        if self._same_role_noun(title) and (match := self._match_title(title, body)) is not None:
            return match
        return self._match_bare_role(title, body, company)

    def _match_title(self, title: str, body: str) -> RecallMatch | None:
        words = list(dict.fromkeys(self._title_words(title)))
        weights = {word: self._weight(word) for word in words}
        matched = tuple(sorted(word for word, weight in weights.items() if weight))
        if not matched:
            return None
        coverage = sum(weight for weight in weights.values() if weight == CORE_WEIGHT) / len(words)
        body_terms = tuple(sorted(find_terms(body[:BODY_CHARS], self.signal.phrases)))
        if (coverage < MIN_CORE_COVERAGE and len(body_terms) < MIN_BODY_TERMS_FOR_RELATED
                and not recombines_lead_and_field(title[:TITLE_CHARS], self.role_terms)):
            return None
        # Rarity among the run's titles only orders the matches.
        total = sum(self._idf(word) for word in words)
        title_score = sum(self._idf(word) * weight for word, weight in weights.items()) / total if total else 0.0
        body_score = min(len(body_terms), BODY_TERMS_CAP) / BODY_TERMS_CAP
        score = round(TITLE_SHARE * title_score + (1 - TITLE_SHARE) * body_score, 4)
        return RecallMatch(score=score, title_words=matched, body_terms=body_terms)

    def _match_bare_role(self, title: str, body: str, company: str) -> RecallMatch | None:
        if (len(title) > TITLE_CHARS or not self.ambiguous_nouns
                or len(self.body_signals) < MIN_BODY_TERMS_FOR_RELATED):
            return None
        title = normalize_text(title.strip())
        company = normalize_text(company.strip())
        if company and company != COMPANY_NOT_FOUND:
            # Employer pages can append this exact attribution to their heading.
            title = title.removesuffix(f" at {company}")
        noun = role_title_without_levels(title)
        if noun not in self.ambiguous_nouns:
            return None
        hits = sorted(find_terms(body[:BODY_CHARS], self.body_signals), key=lambda term: (-len(term), term))
        # A long phrase and one of its words count as one signal.
        distinct: list[str] = []
        for term in hits:
            if any(contains_term(other, term) for other in distinct):
                continue
            distinct.append(term)
            if len(distinct) == BODY_TERMS_CAP:
                break
        if len(distinct) < MIN_BODY_TERMS_FOR_RELATED:
            return None
        score = round((1 - TITLE_SHARE) * len(distinct) / BODY_TERMS_CAP, 4)
        return RecallMatch(score=score, title_words=(noun,), body_terms=tuple(sorted(distinct)), bare_role=True)
