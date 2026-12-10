"""The head role noun of a title: the role its main segment ends with, which names the posting's family.

"Account Executive - CFO Solutions" heads with "account executive" (sales), "NetSuite Administrator" with
"administrator" (engineering). A profile's signal word in a modifier or a trailing segment ("CFO", "NetSuite") does
not change that family, so a title headed by another family's role is never kept or rescued by such a word.

The heads below belong to families most profiles do not target. A family yields as a whole when one of the
profile's own role terms (or its pack's) names one of its heads: an engineering profile keeps "engineer", a sales
profile "account executive". A head also yields when a profile role term found in the main segment shares a word
with it ("Finance Business Partner Manager" for a "finance business partner" profile).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from ultron.core.rules.hard_filters_data import ROLE_LEVEL_WORDS
from ultron.core.rules.term_matching import find_terms, normalize_text, noun_stem
from ultron.core.rules.title_synonyms import expand_role_terms

OTHER_FAMILY_HEADS: dict[str, tuple[str, ...]] = {
    "sales": (
        "account executive", "account manager", "sales representative", "sales development representative",
        "business development representative", "business development manager", "business development executive",
        "partnerships manager", "partnership manager", "partner manager", "sdr", "bdr",
    ),
    "engineering": ("engineer", "developer", "programmer", "administrator", "engineering manager"),
}
# The main segment of a title ends at its first separator: "Engineering Manager, Commercial Systems", or a dash after
# a space even with no space after it ("NetSuite Engineer -end-to-end ownership"); "Full-Stack" stays one word.
_SEGMENT_SPLIT_RE = re.compile(r"\s[-–—|]|[,(\[:;]")
_WORD_RE = re.compile(r"\w+")
# A title read for its head is cut at this length: page fields are not capped at extraction.
_TITLE_CHARS = 200


def _main_segment_words(title: str) -> list[str]:
    """The words of the title's main segment, without trailing level words ("Engineer II", "Developer Senior")."""
    segment = _SEGMENT_SPLIT_RE.split(normalize_text(title[:_TITLE_CHARS]), maxsplit=1)[0]
    words = _WORD_RE.findall(segment)
    while len(words) > 1 and words[-1] in ROLE_LEVEL_WORDS:
        words.pop()
    return words


def _stemmed(text: str) -> str:
    """``text`` with each word replaced by its noun stem, padded with spaces ("account executives" -> " account executiv ")."""
    return " " + " ".join(noun_stem(word) for word in _WORD_RE.findall(normalize_text(text))) + " "


@lru_cache(maxsize=64)
def _profile_heads(role_terms: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(foreign heads, expanded role terms)``: the heads of the families none of ``role_terms`` names.

    A term names a head in any of its noun forms: "software engineers" names "engineer".
    """
    expanded = tuple(expand_role_terms(role_terms))
    stemmed_terms = [_stemmed(term) for term in expanded]
    foreign = tuple(
        head for heads in OTHER_FAMILY_HEADS.values()
        if not any(_stemmed(head) in term for term in stemmed_terms for head in heads)
        for head in heads
    )
    return foreign, expanded


def other_family_head(title: str, role_terms: Iterable[str]) -> str:
    """The other family's role that heads ``title`` for a profile with ``role_terms``, or ``""``.

    ``role_terms`` are the profile's role terms (role focus terms, target titles, pack role terms).
    """
    terms = tuple(dict.fromkeys(str(term).strip() for term in role_terms if str(term or "").strip()))
    if not terms:
        return ""  # a profile with no role terms names no family to compare with
    foreign, expanded = _profile_heads(terms)
    words = _main_segment_words(str(title or ""))
    if not words or not foreign:
        return ""
    segment = " ".join(words)
    head = next((head for head in foreign if segment == head or segment.endswith(f" {head}")), "")
    if not head:
        return ""
    head_words = set(head.split())
    if any(head_words & set(_WORD_RE.findall(normalize_text(term))) for term in find_terms(segment, expanded)):
        return ""
    return head
