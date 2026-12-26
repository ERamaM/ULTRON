"""Demand-pull discovery: posting titles that show an employer hires the profile's role family, and their boards.

A web-search hit or a feed posting whose title fits the profile is evidence that its employer is hiring for this
search right now. ``discover ats`` sweeps that employer's whole board before speculative seeds, and ``seeds verify``
only guesses a board for a feed company name when such a posting named it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from types import SimpleNamespace
from typing import Any

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.decision.unit import profile_role_terms
from ultron.core.discovery.prefilter import passes_coarse_prefilter
from ultron.core.discovery.query_plan import planned_query_titles
from ultron.core.discovery.title_vocabulary import TitleVocabulary, build_title_vocabulary
from ultron.core.rules.hard_filters_data import ROLE_FAMILY_PASS_SCORE
from ultron.core.rules.role_matching import (
    RoleNegatives,
    role_family_nouns,
    role_negatives_for,
    role_title_without_levels,
    score_role_family,
    title_names_role_family,
)
from ultron.core.rules.term_matching import find_terms, noun_stem, terms_with_all_words
from ultron.core.rules.title_heads import other_family_head
from ultron.core.rules.title_synonyms import normalize_role_title
from ultron.core.vocabulary import VocabularyPack, active_pack

# Candidate rows ``discover ats`` builds itself: their boards are already being swept.
_BOARD_SOURCE_TYPE = "ats_api"
# Fields of a proposal that tie a company to a board or a site; a feed hint with none of them is only a name.
_BOARD_EVIDENCE_FIELDS = ("domain", "ats", "board", "careers_url")


_BOARD_TITLE_CHARS = 200


def _listing_title(title: str) -> str:
    """The bounded board title with leading and trailing levels removed."""
    return role_title_without_levels(title[:_BOARD_TITLE_CHARS])


def _board_aliases(profile: dict, role_terms: tuple[str, ...], vocabulary: VocabularyPack) -> frozenset[str]:
    """Whole query titles and short ambiguity cues corroborated by the profile's role nouns."""
    family = {noun_stem(noun) for noun in role_family_nouns(role_terms)}
    if not family:
        return frozenset()
    ambiguity = (profile.get("criteria") or {}).get("role_ambiguity_terms") or vocabulary.ambiguity_terms
    aliases = {*planned_query_titles(profile), *ambiguity}
    return frozenset(
        key for alias in aliases if isinstance(alias, str) and (key := _listing_title(alias))
        and any(noun_stem(noun) in family for noun in role_family_nouns((key,)))
    )


@dataclass(frozen=True, slots=True)
class RoleFamilyTitles:
    """Decides from a title alone whether a posting belongs to the profile's role family.

    A title fits when it names a role term of the profile (or one of its synonyms), also with its words reordered
    ("Manager, Strategic Finance"), or when it names the family noun of a role term together with a role signal
    term as a whole word ("Senior Financial Data Analyst / FP&A Business Partner" for an FP&A profile). With a vocabulary pack (AI/ML), passing the pack's coarse family
    prefilter is enough too: it already requires a family signal and a technical role word in the title.
    """

    role_terms: tuple[str, ...]
    signal_terms: tuple[str, ...]
    vocabulary: VocabularyPack
    negatives: RoleNegatives
    title_vocabulary: TitleVocabulary
    board_aliases: frozenset[str] = frozenset()

    @classmethod
    def from_profile(cls, profile: Mapping[str, Any] | None) -> RoleFamilyTitles:
        """The matcher for ``profile`` (its role terms, role signal terms, specialties and vocabulary pack)."""
        profile = dict(profile or {})
        criteria = profile.get("criteria") or {}
        vocabulary = active_pack(profile)
        signals = (*(criteria.get("role_signal_terms") or ()), *(criteria.get("specialties") or ()))
        role_terms = profile_role_terms(profile, vocabulary)
        title_vocabulary = build_title_vocabulary(criteria, vocabulary=vocabulary)
        return cls(
            role_terms=role_terms,
            signal_terms=tuple(str(term) for term in signals if str(term or "").strip()),
            vocabulary=vocabulary,
            negatives=role_negatives_for(profile),
            title_vocabulary=title_vocabulary,
            board_aliases=_board_aliases(profile, title_vocabulary.role_terms, vocabulary),
        )

    def matches(self, title: str) -> bool:
        """Whether ``title`` shows a posting of the profile's role family."""
        title = str(title or "").strip()
        if not title:
            return False
        if self.title_vocabulary.ai_profile and passes_coarse_prefilter(
            SimpleNamespace(title=title, location="", remote_hint=""),
            title_vocabulary=self.title_vocabulary, vocabulary=self.vocabulary,
        ):
            return True
        score, _signals = score_role_family(
            title, "", allowed_terms=self.role_terms, vocabulary=self.vocabulary, negatives=self.negatives,
        )
        normalized = normalize_role_title(title.lower())
        if score >= ROLE_FAMILY_PASS_SCORE or terms_with_all_words(normalized, self.title_vocabulary.role_terms):
            return True
        return bool(self.role_terms) and title_names_role_family(normalized, self.role_terms) and bool(
            find_terms(title, self.signal_terms))


    def matches_board_alias(self, title: str) -> bool:
        """Allow a corroborated, whole-title alias as discovery evidence on a board already selected."""
        return (bool(self.board_aliases)
                and _listing_title(title) in self.board_aliases
                and not find_terms(title, self.title_vocabulary.excluded_terms)
                and not other_family_head(title, self.title_vocabulary.role_terms))

    def keeps_board_listing_open(self, title: str) -> bool:
        """Whether a title is positive evidence for continuing a bounded board listing."""
        return self.matches_board_alias(title) or self.matches(title)


def family_titles(profile: Mapping[str, Any]) -> Callable[[str], bool]:
    """``RoleFamilyTitles.matches`` for ``profile``, answering each title once per process.

    A search asks about the same titles when it picks, orders and shows its postings.
    """
    return _family_titles(json.dumps(profile, ensure_ascii=False, sort_keys=True, default=str))


@lru_cache(maxsize=4)
def _family_titles(profile: str) -> Callable[[str], bool]:
    return lru_cache(maxsize=100_000)(RoleFamilyTitles.from_profile(json.loads(profile)).matches)



def candidate_title(row: Mapping[str, Any]) -> str:
    """The posting title a candidate row carries (the ATS title, else the search hit's title)."""
    return str(row.get("ats_title") or row.get("hit_title") or "").strip()


def demand_board_keys(candidates: Iterable[Mapping[str, Any]], titles: RoleFamilyTitles) -> frozenset[str]:
    """``ats:board`` keys of the boards that web-search and feed candidates fitting the role family point to.

    The board comes from the candidate's own ATS URL only: a URL is evidence for that one board, never for a board
    named after the company the hit claims. Candidates ``discover ats`` built from a board are skipped.
    """
    keys: set[str] = set()
    for row in candidates:
        if row.get("source_type") == _BOARD_SOURCE_TYPE or not titles.matches(candidate_title(row)):
            continue
        seed = extract_seed_from_url(str(row.get("source_url") or ""), "")
        if seed is not None:
            keys.add(":".join(seed_identity(seed.ats, seed.board_identifier)))
    return frozenset(keys)


def has_board_evidence(row: Mapping[str, Any]) -> bool:
    """Whether a proposal names a domain, an ATS board or a careers URL (not only a company name)."""
    return any(str(row.get(field) or "").strip() for field in _BOARD_EVIDENCE_FIELDS)


def demanded_hint(row: Mapping[str, Any], titles: RoleFamilyTitles) -> bool:
    """Whether a feed company hint is worth verifying: it names a board or a domain, or a posting of the role family.

    A hint with only a company name can only be resolved by guessing board slugs, which never confirms the board.
    It is still worth the guesses when the feed posting that named the company fits the profile: the guessed board
    that lists that posting is queried with the hint boards.
    """
    return has_board_evidence(row) or titles.matches(str(row.get("title") or ""))
