"""Recognize source sentences that state work eligibility or workplace requirements."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.term_matching import normalize_text

# Each expression is a bounded set of word alternatives. A group must match in full before a sentence is quoted.
_VISA = (
    r"\b(?:visas?|visados?|sponsorship|patrocinio|work permits?|right to work|droit de travailler)\b",
    r"\b(?:sponsor\w*|disponible|required|must|already|available|ofrece|exige|obligatoire|eligible|autoris\w*)\b",
)
_RESIDENCE = (
    r"\b(?:candidates?|candidats?|candidatures?|applicants?|applications?|personas candidatas|employees|candidaturas)\b",
    r"\b(?:resid\w*|live in|located in|based in|not eligible|not open|n'acceptons pas|limited to|en dehors de)\b",
    r"\b(?:must|required|only|not|deb\w*|se aceptan|doivent|limite\w*|limited|n'acceptons pas)\b",
)
_REMOTE = (
    r"\b(?:only (?:from|within|in)|no geographic restrictions|solo desde|uniquement depuis)\b",
    r"\b(?:remote|remoto|teletravail|role|position|poste)\b",
)
_WORKSITE = (
    r"\b(?:offices?|oficina|oficinas|bureau|presencial\w*|hybride)\b",
    r"\b(?:attend|attendance|obligatori\w*|must|requires?|requiere|required|presence|hybride)\b",
    r"\b(?:attend|attendance|days?|day|jours?|dias?|asistencia|presencial\w*|presence|you|employees)\b",
)
_RULES = tuple(tuple(re.compile(term) for term in group) for group in (_VISA, _RESIDENCE, _REMOTE, _WORKSITE))


def eligibility_quotes(sentences: Iterable[str], max_chars: int) -> tuple[list[str], bool]:
    """Return bounded complete source sentences and whether a detected quote could not fit."""
    quotes: list[str] = []
    remaining = max_chars
    omitted = False
    for sentence in dict.fromkeys(sentences):
        normalized = normalize_text(sentence).replace("\u2019", "'")
        groups = _RULES[:-1] if "microsoft office" in normalized else _RULES
        if not any(all(term.search(normalized) for term in group) for group in groups):
            continue
        if len(sentence) > remaining:
            omitted = True
            continue
        quotes.append(sentence)
        remaining -= len(sentence)
    return quotes, omitted
