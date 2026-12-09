"""Ambiguity scoring determining whether a posting needs secondary review."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ultron.core.models import ClassificationSignals, ExtractedJob, ExtractionMeta, JobEvaluation
from ultron.core.rules.hard_filters_data import ROLE_FIELD_PREPOSITIONS, ROLE_LEVEL_WORDS
from ultron.core.rules.role_matching import role_family_nouns
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.core.vocabulary import EMPTY_PACK, VocabularyPack

KEEP_BASE_SCORE = 85
ELIGIBILITY_DISCARD_SCORE = 62
OTHER_DISCARD_SCORE = 50
ROLE_DISCARD_SCORE = 30
CLOSED_DISCARD_SCORE = 6
SIGNAL_SCORE = 10
CONFLICT_SCORE = 16
ROLE_TEXT_SCORE = 15


class AmbiguityScorer:
    """Calculates the existing 0..100 agent-review gate score.

    Role-family text signals come from the active vocabulary pack (none with an empty pack).
    """

    def __init__(self, vocabulary: VocabularyPack = EMPTY_PACK) -> None:
        self.vocabulary = vocabulary

    def score(
        self,
        job: ExtractedJob,
        fallback: JobEvaluation,
        *,
        extraction_meta: ExtractionMeta | None = None,
        classification_signals: ClassificationSignals | None = None,
    ) -> int:
        """Return an ambiguity score and human-readable reasons for ``job``."""
        if fallback.keep:
            score = KEEP_BASE_SCORE
            if classification_signals and classification_signals.role_ambiguous:
                score += 6
            if classification_signals and classification_signals.remote_conflict:
                score += 8
            return self._clamp(score)
        score = self._category_score(fallback.discard_category)
        low_text = f"{job.title}\n{job.remote_text}\n{job.body_text[:2600]}".lower()
        score += self._text_signal_score(low_text, fallback.discard_category, self.vocabulary)
        if not fallback.eligibility:
            score += SIGNAL_SCORE
        if len(job.body_text or "") > 9000:
            score += 4
        score += self._classification_score(classification_signals, fallback.discard_category, low_text)
        if extraction_meta is not None and extraction_meta.field_conflicts:
            score += min(12, 4 * len(extraction_meta.field_conflicts))
        return self._clamp(score)

    @staticmethod
    def _category_score(category: str | None) -> int:
        return {
            "eligibility_scope": ELIGIBILITY_DISCARD_SCORE,
            "remote_policy": ELIGIBILITY_DISCARD_SCORE,
            "seniority": ELIGIBILITY_DISCARD_SCORE,
            "other": OTHER_DISCARD_SCORE,
            "role_family": ROLE_DISCARD_SCORE,
            "closed_or_invalid": CLOSED_DISCARD_SCORE,
        }.get(category or "other", 0)

    @staticmethod
    def _text_signal_score(low_text: str, category: str | None, vocabulary: VocabularyPack = EMPTY_PACK) -> int:
        score = 0
        if find_terms(low_text, ("timezone", "time zone", "cet", "cest", "emea")):
            score += SIGNAL_SCORE
        if find_terms(low_text, ("remote",)) and find_terms(low_text, ("hybrid", "onsite", "on-site")):
            score += CONFLICT_SCORE
        if category == "role_family":
            title_low = low_text.split("\n", 1)[0]
            signals = vocabulary.ambiguity_text_signals
            if not find_terms(title_low, vocabulary.role_terms) and find_terms(low_text, signals):
                score += ROLE_TEXT_SCORE
        return score

    @staticmethod
    def _classification_score(signals: ClassificationSignals | None, category: str | None, low_text: str) -> int:
        if signals is None:
            return 0
        score = 0
        if signals.role_ambiguous:
            score += 18
        if signals.remote_conflict is True and find_terms(low_text, ("remote",)):
            score += 12
        if signals.seniority_ambiguous:
            score += 10
        if signals.role_score >= 0 and category == "role_family":
            score += 18
        return score

    @staticmethod
    def _clamp(value: int) -> int:
        return max(0, min(100, value))


_ROLE_TERM_SOURCES = ("role_focus_terms", "target_titles", "role_signal_terms", "specialties")
_ROLE_TITLE_SOURCES = ("role_focus_terms", "target_titles")
# Joining words of English role terms ("head of finance"); Romance ones are in ROLE_FIELD_PREPOSITIONS.
_JOINING_WORDS = frozenset({"of", "and", "the", "for", "in", "on", "with", "to"})
# A signal word this long also matches its suffixed forms ("finance" -> "financial"); shorter ones match whole.
_PREFIX_MIN_CHARS = 5
# Title words read for the signal: page fields are not capped at extraction.
_TITLE_CHARS = 300


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", normalize_text(text))


def criteria_strings(criteria: Mapping[str, Any], keys: tuple[str, ...]) -> list[str]:
    """The non-blank strings listed under ``keys`` of profile ``criteria`` (a mapping), in order."""
    return [term for key in keys if isinstance(criteria.get(key), (list, tuple))
            for term in criteria[key] if isinstance(term, str) and term.strip()]


@dataclass(frozen=True, slots=True)
class RoleTitleSignal:
    """The words of a profile's own role terms that mark a title as its role family.

    Signal words come from ``role_focus_terms``, ``target_titles``, ``role_signal_terms`` and ``specialties``.
    Level words and the profile's seniority terms never count, and neither does a family noun that only ever ends
    a term ("manager", "analyst"): every function has managers, so "Business Audit Manager" says nothing about a
    finance profile. A word shared by two or more terms is the family's core ("finance", "financial"); when no word
    is shared, every remaining word counts. A title also carries the signal when it holds one of the terms whole.
    """

    phrases: tuple[str, ...] = ()
    words: frozenset[str] = frozenset()
    # The other non-level, non-noun words of the role terms ("accounting", "controlling"): too weak to mark a title
    # alone, but ``core.decision.semantic_recall`` reads them as supporting evidence.
    related: frozenset[str] = frozenset()
    # Level, joining and seniority words and the bare family nouns: words that say nothing about the family.
    ignored: frozenset[str] = frozenset()

    @classmethod
    def from_criteria(cls, criteria: Mapping[str, Any] | None) -> RoleTitleSignal:
        """Build the signal from profile ``criteria`` (no terms gives an empty signal, which never judges)."""
        criteria = criteria if isinstance(criteria, Mapping) else {}
        phrases = tuple(dict.fromkeys(" ".join(normalize_text(term).split())
                                      for term in criteria_strings(criteria, _ROLE_TERM_SOURCES)))
        seniority = criteria.get("seniority") if isinstance(criteria.get("seniority"), Mapping) else {}
        level_terms = criteria_strings(seniority, ("preferred_terms", "excluded_terms"))
        ignored = {*ROLE_LEVEL_WORDS, *ROLE_FIELD_PREPOSITIONS, *_JOINING_WORDS,
                   *(word for term in level_terms for word in _words(term))}
        qualifiers = {word for phrase in phrases for word in _words(phrase)[:-1]}
        ignored |= role_family_nouns(criteria_strings(criteria, _ROLE_TITLE_SOURCES)) - qualifiers
        counts = Counter(word for phrase in phrases for word in set(_words(phrase)))
        candidates = {word for word in counts if len(word) >= 2 and word not in ignored}
        core = {word for word in candidates if counts[word] >= 2} or candidates
        return cls(phrases=phrases, words=frozenset(core), related=frozenset(candidates - core),
                   ignored=frozenset(ignored))

    @property
    def configured(self) -> bool:
        """Whether the profile gave any role words to judge a title by."""
        return bool(self.words or self.phrases)

    def hits(self, title: str) -> frozenset[str]:
        """The signal words (and whole role terms) the title holds."""
        title = title[:_TITLE_CHARS]
        found = {signal for word in _words(title) for signal in self.words if _word_matches(word, signal)}
        return frozenset(found | set(find_terms(title, self.phrases)))

    def matches(self, title: str) -> bool:
        """Whether the title carries the profile's role family (always true without configured terms)."""
        return not self.configured or bool(self.hits(title))


def _word_matches(word: str, signal: str) -> bool:
    """``word`` is ``signal`` or, for a long signal, a suffixed form of it (a final silent "e" dropped)."""
    if word == signal:
        return True
    if len(signal) < _PREFIX_MIN_CHARS:
        return False
    return word.startswith(signal.removesuffix("e"))
