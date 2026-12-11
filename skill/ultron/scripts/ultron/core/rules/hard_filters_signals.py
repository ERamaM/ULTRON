"""Context-sensitive text signals used by the hard filters.

Each helper decides whether one lexical match is really the signal it resembles
("closed-loop" is not a closed posting, "Georgia" may be the country, "not remote"
is not a remote hint). They are pure functions over text so they stay testable.
"""

from __future__ import annotations

import re
from functools import lru_cache

from ultron.core.rules.hard_filters_data import (
    AGENCY_EXEMPTABLE_CLOSED_PHRASES,
    CLOSED_STATUS_AGENCY_SUFFIX_PATTERN,
    CLOSED_STATUS_PHRASES,
    DISALLOWED_REMOTE_TERMS,
    REMOTE_HINT_TERMS,
)
from ultron.core.rules.term_matching import normalize_text

_REMOTE_HINT_NEGATION = re.compile(r"(?:\bnot-|\bnon-|\bisn't\b|\bnot\b|\bno\b)\s*$")
_REMOTE_NON_WORK_SUFFIX = re.compile(
    r"^[ \t]+(?:access|sensing|desktop|procedure[ \t]+calls?|control|servers?"
    r"|(?:work[ \t]+)?(?:reimbursement|stipend|allowance|budget|equipment"
    r"|(?:option[ \t]+)?during[ \t]+(?:pregnancy|parental leave|maternity leave|paternity leave)))\b",
    re.IGNORECASE,
)
_DISTRIBUTED_TEAM_HINT = re.compile(r"\bdistributed teams?\b", re.IGNORECASE)
_GEORGIA_COUNTRY_CUES = re.compile(r"\b(?:tbilisi|batumi|caucasus)\b")
_GEORGIA_US_CUES = re.compile(r"\b(?:atlanta|savannah|ga|usa|united states)\b")


CLOSED_STATUS_AGENCY_SUFFIX_RE = re.compile(CLOSED_STATUS_AGENCY_SUFFIX_PATTERN, re.IGNORECASE)
_TYPOGRAPHIC_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})
# Every phrase at every position (zero-width lookahead), longest first, in one scan.
_CLOSED_STATUS_PHRASES_RE = re.compile(
    r"(?<![^\W_])(?=("
    + "|".join(re.escape(phrase) for phrase in sorted(CLOSED_STATUS_PHRASES, key=lambda p: (-len(p), p)))
    + r")(?![^\W_]))"
)
# "Applications accepted until the position has been filled" describes the future, not a closed posting.
# Only a condition in the same clause counts: a comma ends it, so an introductory clause ("If you reached this
# page, we are no longer accepting applications") never exempts the closure that follows. "after" is not a
# condition word ("After careful review we are not accepting applications" is a closure).
_CLOSED_STATUS_CONDITION_BEFORE_RE = re.compile(
    r"\b(?:until|till|once|when|whenever|if|unless|before|hasta que|una vez que|cuando|si|sobald|bis|wenn"
    r"|jusqu'a ce que|des que|lorsque|quand|ate que|fino a quando|finche|totdat|zodra|do czasu|sampai)\b"
    r"[^.;:!?\n,]{0,40}$"
)
# French "pourvu de/d'" means "provided with" ("le poste est pourvu d'un vehicule").
_PROVIDED_WITH_AFTER_RE = re.compile(r"\s+(?:d'|de\b|du\b|des\b)")


@lru_cache(maxsize=64)
def _term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(r"\b" + re.escape(term) + r"\b", re.IGNORECASE)


# Require a work predicate or a label for the adverb: duties such as monitoring equipment
# remotely or designing remotely operated machinery say nothing about the applicant's workplace.
_REMOTE_OR_WORK_ADVERB = re.compile(
    r"\bremote\b|\bremotely[ \t-]+based\b"
    r"|\b(?:work(?:s|ing)?|(?:you|team|role|position|job|employees?|candidates?)[ \t]+"
    r"(?:(?:can|may|will|could)[ \t]+be|is|are)[ \t]+(?:based|located|performed|done))"
    r"[ \t]+(?:(?:fully|entirely|100%)[ \t]+)?remotely\b"
    r"|^[ \t]*(?:(?:fully|entirely|100%)[ \t]+)?remotely[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# Match an explicit work-mode denial, excluding technical nouns ("no remote access/sensing") and hiring
# qualifications ("no remote work experience required"). Horizontal spacing keeps the denial in one clause.
_REMOTE_WORK_MODE = r"(?:(?:fully|entirely|100%)[ \t-]+)?remote"
_REMOTE_DENIED_BEFORE_RE = re.compile(
    r"\b(?:not|no|never|non|isn't|aren't)[ \t-]+" + _REMOTE_WORK_MODE
    + r"\b(?:[ \t]*(?=$|[.,:;!?)\n\u2013\u2014])"
    r"|[ \t]+(?:and|but|for|only)\b"
    r"|[ \t]+(?:options?|roles?|positions?|jobs?|arrangements?|work(?:ing)?)\b"
    r"(?![ \t]+(?:(?:is|are)[ \t]+)?(?:experience|requirements?|restrictions?|limits?|limitations?|authorization|required|needed|mandatory|necessary)\b))"
)
_REMOTE_DENIED_AFTER_RE = re.compile(
    r"\b(?:" + _REMOTE_WORK_MODE + r"(?:[ \t]+(?:work(?:ing)?|options?))?|working[ \t]+remotely)[ \t]+"
    r"(?:(?:is|are)[ \t]+)?"
    r"(?:(?:not|never)[ \t]+(?:allowed|available|offered|permitted|an[ \t]+option)"
    r"|unavailable|prohibited)\b"
)
_REMOTE_DENIED_ABILITY_RE = re.compile(
    r"\b(?:cannot|can't|can[ \t]+not|may[ \t]+not|must[ \t]+not|not[ \t]+(?:allowed|permitted)[ \t]+to)"
    r"[ \t]+(?:work|be[ \t]+(?:based|located))[ \t]+(?:(?:fully|entirely)[ \t]+)?remotely\b"
)
_REMOTE_DENIED_LABEL_RE = re.compile(
    r"\bremote(?:[ \t-]+eligible)?[ \t]*[?:][ \t]*(?:no|false)[ \t]*(?=$|[.,;!?)\n\u2013\u2014])"
)


# Restrictions on cross-border work are separate from blanket bans.
_REMOTE_GEOGRAPHIC_DENIAL_SUFFIX_RE = re.compile(
    r"[ \t]+(?:from[ \t]+)?(?:outside(?:[ \t]+of)?|beyond)[ \t]+"
)


def explicitly_denies_full_remote(text: str) -> bool:
    """Whether a posting or work-mode label explicitly denies a fully remote arrangement."""
    low = normalize_text(text).translate(_TYPOGRAPHIC_APOSTROPHES)
    return any(
        not _REMOTE_GEOGRAPHIC_DENIAL_SUFFIX_RE.match(low, match.end())
        for pattern in (
            _REMOTE_DENIED_BEFORE_RE, _REMOTE_DENIED_AFTER_RE, _REMOTE_DENIED_ABILITY_RE, _REMOTE_DENIED_LABEL_RE,
        )
        for match in pattern.finditer(low)
    )


def georgia_window_is_us_state(window: str) -> bool:
    """True when the text around "Georgia" points at the US state, not the country."""
    low = window.lower()
    if _GEORGIA_COUNTRY_CUES.search(low):
        return False
    if _GEORGIA_US_CUES.search(low):
        return True
    return re.search(r"\bu\.s\.", low) is not None


def closed_match_is_technical_or_negated(low: str, match: re.Match[str]) -> bool:
    """True for "closed-loop" style compounds and for "not closed" / "never closed"."""
    suffix = low[match.end() : match.end() + 32]
    if len(suffix) > 1 and suffix[0] == "-" and suffix[1].isalpha():
        return True
    prefix = low[max(0, match.start() - 45) : match.start()]
    return re.search(r"\b(?:not|isn't|never)\s+$", prefix) is not None


# "Remote" set apart in a title: in brackets or after a separator ("Engineer (Remote, LATAM)", "Engineer - Remote"),
# or leading a segment ("Remote - Engineer"). "Remote Sensing Engineer" names a field, not a work mode.
_TITLE_REMOTE_RE = re.compile(
    r"(?:^|[(\[,|:/–—]|\s-) *(?:(?:100%|fully) +)?remote *(?:$|[)\],|:/–—]|- )"
)
_TITLE_LENGTH = 200


def title_states_remote(title: str) -> bool:
    """Whether a job title sets "Remote" apart as the work mode and names no hybrid or on-site work."""
    low = normalize_text(title)[:_TITLE_LENGTH]
    return _TITLE_REMOTE_RE.search(low) is not None and not any(term in low for term in DISALLOWED_REMOTE_TERMS)


def has_remote_work_hint(text: str, *, adverb: bool = False) -> bool:
    """True when the text names remote work, ignoring "not remote" and bare "distributed".

    With ``adverb``, "remotely" counts in a work context ("Work remotely from anywhere", "100% remotely based").
    A board header such as "we're hiring remotely" is no remote field on its own.
    """
    for term in REMOTE_HINT_TERMS:
        if term == "distributed team":
            pattern = _DISTRIBUTED_TEAM_HINT
        elif term == "remote" and adverb:
            pattern = _REMOTE_OR_WORK_ADVERB
        else:
            pattern = _term_pattern(term)
        for match in pattern.finditer(text):
            if term == "remote":
                prefix = text[max(0, match.start() - 24) : match.start()]
                if _REMOTE_HINT_NEGATION.search(prefix):
                    continue
                suffix = text[match.end() : match.end() + 40]
                if _REMOTE_NON_WORK_SUFFIX.search(suffix):
                    continue
            return True
    return False


def closure_is_conditional(text: str, start: int) -> bool:
    """Identify a conditional clause before a potential closure signal."""
    return bool(_CLOSED_STATUS_CONDITION_BEFORE_RE.search(text, max(0, start - 60), start))


def has_closed_status_phrase(text: str) -> bool:
    """Whole-phrase ``CLOSED_STATUS_PHRASES`` match, accent- and apostrophe-insensitive.

    "Not accepting applications from agencies" style boilerplate does not count (see
    ``AGENCY_EXEMPTABLE_CLOSED_PHRASES``), nor does a phrase in a condition ("until the position has been
    filled") or French "pourvu de" (provided with). Shared by the hard filters and the extractor's
    ``is_open_hint``.
    """
    low = normalize_text(text).translate(_TYPOGRAPHIC_APOSTROPHES)
    for match in _CLOSED_STATUS_PHRASES_RE.finditer(low):
        phrase = match.group(1)
        end = match.start() + len(phrase)
        if phrase in AGENCY_EXEMPTABLE_CLOSED_PHRASES and CLOSED_STATUS_AGENCY_SUFFIX_RE.match(low, end):
            continue
        if closure_is_conditional(low, match.start()):
            continue
        if phrase.endswith(("pourvu", "pourvue")) and _PROVIDED_WITH_AFTER_RE.match(low, end):
            continue
        return True
    return False


# A sentence saying where this hire may work ("This role can be based remotely or from one of our offices",
# "you may work fully remotely", "there is no minimum in-office requirement"), unlike a company blurb ("we are
# remote-friendly") or product text ("so our customers can work remotely"): the subject must be the hire or the
# role. Part-time remote work ("can work remotely two days a week") is hybrid, not an option.
_REMOTE_OPTION_RE = re.compile(
    r"\b(?:you|(?:this|the)\s+(?:role|position|job|opportunity)|the\s+successful\s+(?:candidate|applicant)"
    r"|candidates|applicants)\s+(?:can|may|could)\s+(?:also\s+)?"
    r"(?:be\s+(?:based|located|performed|done)\s+(?:fully\s+)?remotely|work\s+(?:fully\s+)?remotely)\b"
    r"|\bno\s+minimum\s+(?:in-office|in\s+office|office)\b"
)
# A part-week qualifier anywhere in the sentence ("Two days a week, you can work remotely", "you can work remotely
# on Fridays", "up to 40% of the time") makes the remote statement hybrid. "From day one" and "every day" do not.
_PART_TIME_REMOTE_RE = re.compile(
    r"\b(?:(?:\d+|one|two|three|four|a\s+few|few|some|certain|several|selected)\s+days?|weekly|occasionally"
    r"|sometimes|up\s+to|per\s+week|a\s+week|each\s+week|part\s+of\s+the\s+week"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)days?)\b|%"
)
# A negation earlier in the same sentence ("This is not a role that can be performed remotely") denies the option.
_NEGATION_RE = re.compile(r"\b(?:not|never|no\s+longer|cannot)\b|n't\b")
_SENTENCE_BREAK_RE = re.compile(r"[.;!?\n]")


def _sentence_bounds(text: str, start: int, end: int, reach: int = 300) -> tuple[int, int]:
    """Start and end of the sentence holding ``text[start:end]``, at most ``reach`` characters on each side."""
    window_start, window_end = max(0, start - reach), min(len(text), end + reach)
    breaks_before = [found.end() for found in _SENTENCE_BREAK_RE.finditer(text, window_start, start)]
    after = _SENTENCE_BREAK_RE.search(text, end, window_end)
    return (breaks_before[-1] if breaks_before else window_start), (after.start() if after else window_end)


def _is_remote_option(text: str, match: re.Match[str]) -> bool:
    sentence_start, sentence_end = _sentence_bounds(text, match.start(), match.end())
    return not (
        _PART_TIME_REMOTE_RE.search(text, sentence_start, sentence_end)
        or _NEGATION_RE.search(text, sentence_start, match.start())
    )


def states_remote_option(text: str) -> bool:
    """True when ``text`` says this role may be done remotely (see ``_REMOTE_OPTION_RE``): not part of the week, and
    not negated earlier in the sentence."""
    low = normalize_text(text).translate(_TYPOGRAPHIC_APOSTROPHES)
    return any(_is_remote_option(low, match) for match in _REMOTE_OPTION_RE.finditer(low))
