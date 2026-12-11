"""Select bounded source quotes for the agent's sweep evaluation."""

from __future__ import annotations

import re
from collections.abc import Mapping

from ultron.core.extractors.text import BODY_SCAN_LIMIT, collapse_whitespace, evidence_sentences
from ultron.core.privacy import redact
from ultron.core.rules.eligibility_evidence import eligibility_quotes
from ultron.core.rules.term_matching import normalize_text, noun_stem

ELIGIBILITY_QUOTE_CHARS = 600
REQUIREMENT_QUOTE_CHARS = 800
_PROMPT_SCAN_CHARS = 4_000
_WORD = re.compile(r"\b[^\W\d_]{3,}\b")
_PROMPT_FILLERS = frozenset({
    "accept", "allowed", "avoid", "company", "exclude", "excluded", "from", "having", "industry", "jobs", "looking",
    "never", "only", "posting", "preferred", "require", "required", "role", "roles", "salary", "sector", "setting",
    "than", "that", "the", "their", "them", "there", "these", "they", "this", "those", "with", "work", "workplace",
})
_MANAGEMENT_SIGNAL = re.compile(
    r"\b(?:direct reports?|people management|line manage(?:r|s|ment)?|"
    r"(?:manag(?:e[sd]?|ing)|supervis(?:e[sd]?|ing)|lead(?:s|ing)?) (?:a |an |the |our )?(?:team|staff|employees))\b"
)
_REQUIREMENT_SIGNAL = re.compile(
    r"\b(?:must|required|mandatory|prerequisite|minimum qualifications?|requirements?|"
    r"(?:only|cannot|can only|can't) hire in|(?:limited|restricted) to|"
    r"requisit\w*|obligatori\w*|obligatoire|erforderlich|voraussetzung\w*)\b"
)


def _profile_words(text: str) -> set[str]:
    return {noun_stem(word) for word in _WORD.findall(normalize_text(text)) if word not in _PROMPT_FILLERS}


def evaluation_prompt_terms(profile: Mapping[str, object]) -> set[str]:
    """Use configured notes to prioritize source quotes without copying user notes into the batch."""
    prompt = profile.get("prompt")
    return _profile_words(prompt[:_PROMPT_SCAN_CHARS]) if isinstance(prompt, str) else set()


def _requirement_quotes(sentences: list[str], prompt_terms: set[str]) -> tuple[list[str], bool]:
    ranked = []
    for sentence in sentences:
        folded = normalize_text(sentence)
        matching = len(_profile_words(folded) & prompt_terms) if prompt_terms else 0
        management = bool(_MANAGEMENT_SIGNAL.search(folded))
        if matching or management or _REQUIREMENT_SIGNAL.search(folded):
            ranked.append(((matching, management), sentence))
    quotes: list[str] = []
    remaining = REQUIREMENT_QUOTE_CHARS
    omitted = False
    for _, sentence in sorted(ranked, key=lambda match: match[0], reverse=True):
        if len(sentence) > remaining:
            omitted = True
            continue
        quotes.append(sentence)
        remaining -= len(sentence)
    return quotes, omitted


def posting_decision_evidence(body: str, excerpt: str, prompt_terms: set[str]) -> dict:
    """Quote eligibility and other requirements missing from the ordinary preview, within fixed limits."""
    preview = collapse_whitespace(excerpt)
    sentences = [sentence for sentence in evidence_sentences(body) if sentence not in preview]
    eligibility, eligibility_omitted = eligibility_quotes(sentences, ELIGIBILITY_QUOTE_CHARS)
    selected = set(eligibility)
    requirements, requirements_omitted = _requirement_quotes(
        [sentence for sentence in sentences if sentence not in selected], prompt_terms,
    )
    result = {}
    if eligibility:
        result["eligibility_quotes"] = eligibility
    if requirements:
        result["requirement_quotes"] = requirements
    if eligibility_omitted or requirements_omitted or len(body) > BODY_SCAN_LIMIT:
        result["quotes_omitted"] = True
    return redact(result)
