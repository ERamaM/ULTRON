"""Titles that put the field of one profile role term under the lead of another ("Head of Accounting").

A profile listing "head of finance" and "accounting manager" names both the "head of" form and the accounting
field, so "Head of Accounting" belongs to its family although no single term matches it. Both parts come from the
profile's own terms: this module holds no role vocabulary.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.hard_filters_data import ROLE_LEVEL_WORDS
from ultron.core.rules.term_matching import normalize_text

_LEAD_JOINER = " of "
# Words a "<lead> of <field>" title may have before its lead at most ("vice president of finance").
_LEAD_MAX_WORDS = 3


def _main_part_words(text: str) -> list[str]:
    """The words of the first part of a title or term (before a separator), accents folded."""
    part = re.split(r"\s[-–—|]\s|[,;/()]", normalize_text(text), maxsplit=1)[0]
    return re.findall(r"\w+", part)


def _lead_and_field(words: list[str]) -> tuple[str, str]:
    """``(lead, field)`` of a "<lead> of <field>" phrase ("head of finance"), or ``("", "")``."""
    lead, joiner, field = " ".join(words).partition(_LEAD_JOINER)
    if not joiner or not lead or not field or len(lead.split()) > _LEAD_MAX_WORDS:
        return "", ""
    return lead, field


def _term_field(words: list[str]) -> str:
    """A role term's field: its words without level words and without its family noun ("accounting manager" ->
    "accounting", "senior fp&a analyst" -> "fp a"); empty for a one-word term."""
    words = [word for word in words if word not in ROLE_LEVEL_WORDS]
    return " ".join(words[:-1]) if len(words) > 1 else ""


def recombines_lead_and_field(title: str, role_terms: Iterable[str]) -> bool:
    """Whether ``title`` is "<lead> of <field>" with the lead of one role term and the field of another.

    "Head of Accounting" for the terms "head of finance" and "accounting manager": "head of" leads one term and
    "accounting" is what the other manages. Both parts come from the profile's own terms; a title whose field is
    no term's field ("Head of Product Development") does not count.
    """
    lead, field = _lead_and_field(_main_part_words(title))
    if not lead:
        return False
    leads: set[str] = set()
    fields: set[str] = set()
    for term in role_terms:
        words = _main_part_words(str(term or ""))
        term_lead, _term_own_field = _lead_and_field(words)
        if term_lead:
            leads.add(term_lead)
        elif term_field := _term_field(words):
            fields.add(term_field)
    return lead in leads and field in fields
