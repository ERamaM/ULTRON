"""Small, accent-insensitive word-boundary term matching helpers, and the stem shared by a role noun's forms."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache

_SHORT = 200


def normalize_text(text: str) -> str:
    """Unicode-fold accents and lowercase ``text`` for rule matching."""
    text = str(text or "")
    # Terms and titles come back thousands of times in one search; whole posting texts do not.
    return _fold_short(text) if len(text) <= _SHORT else _fold(text)


@lru_cache(maxsize=65_536)
def _fold_short(text: str) -> str:
    return _fold(text)


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    if normalized.isascii():  # No combining characters to remove.
        return normalized.lower()
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def _whole_term(normalized: str, term: str) -> bool:
    # A missing literal cannot satisfy either word boundary. Most catalog rows miss most terms.
    return term in normalized and re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", normalized) is not None


def contains_term(text: str, term: str) -> bool:
    """Return True if normalized ``term`` matches within normalized ``text``."""
    normalized_term = normalize_text(term.strip())
    if not normalized_term:
        return False
    return _whole_term(normalize_text(text), normalized_term)


def find_terms(text: str, terms: Iterable[str]) -> list[str]:
    """Return ordered unique terms from ``terms`` that match in ``text``."""
    found: list[str] = []
    seen: set[str] = set()
    normalized = normalize_text(text)
    for term in terms:
        normalized_term = normalize_text(term.strip())
        if term not in seen and normalized_term and _whole_term(normalized, normalized_term):
            found.append(term)
            seen.add(term)
    return found


def with_hyphen_space_variants(terms: Iterable[str]) -> tuple[str, ...]:
    """``terms`` followed by their hyphen and space spellings: "mid-market" adds "mid market", "key account" adds
    "key-account". Titles spell a profile's terms either way (A/B session sl1: "Mid Market Account Executive" for
    "mid-market")."""
    variants = [variant for term in terms for variant in (term, term.replace("-", " "), term.replace(" ", "-"))]
    return tuple(dict.fromkeys(variant for variant in variants if variant.strip()))


_TITLE_WORD = re.compile(r"[\w+#]+")


def terms_with_all_words(text: str, terms: Iterable[str]) -> list[str]:
    """Multi-word ``terms`` whose words all appear as whole words in ``text``, in any order.

    Job titles reorder role phrases ("Software Engineer, Backend", "Backend Software Engineer" for "backend
    engineer"), so an exact-phrase match misses them. Single-word terms are left to ``find_terms``. Words keep
    their ``+`` and ``#`` ("c++", "c#"), so languages stay apart.
    """
    words = set(_TITLE_WORD.findall(normalize_text(text)))
    found: list[str] = []
    for term in terms:
        term_words = _TITLE_WORD.findall(normalize_text(term))
        if len(term_words) > 1 and term not in found and words.issuperset(term_words):
            found.append(term)
    return found


# Title words read when looking for a phrase whose words are spread out: titles are short, page fields are not.
_MAX_SPREAD_WORDS = 60


def names_phrase_spread(text: str, phrase: str, *, max_gap: int = 2) -> bool:
    """Whether the words of a multi-word ``phrase`` appear in ``text`` in order, with at most ``max_gap`` other words
    between two of them ("Software Development Engineer" names "software engineer"). Single words never match here.
    """
    words = _TITLE_WORD.findall(normalize_text(text))[:_MAX_SPREAD_WORDS]
    target = _TITLE_WORD.findall(normalize_text(phrase))
    if len(target) < 2:
        return False
    for start, word in enumerate(words):
        if word != target[0]:
            continue
        position, matched = start, 1
        while matched < len(target):
            window = words[position + 1:position + 2 + max_gap]
            step = next((offset for offset, candidate in enumerate(window) if candidate == target[matched]), None)
            if step is None:
                break
            position, matched = position + 1 + step, matched + 1
        if matched == len(target):
            return True
    return False


def names_phrase_with_fillers(text: str, phrase: str, fillers: Iterable[str]) -> bool:
    """Whether ``text`` holds the words of a multi-word ``phrase`` in order, each gap being at most one word from
    ``fillers`` ("Backend Software Engineer" names "backend engineer" when "software" is a filler).
    """
    allowed = {normalize_text(word) for word in fillers}
    words = _TITLE_WORD.findall(normalize_text(text))[:_MAX_SPREAD_WORDS]
    target = _TITLE_WORD.findall(normalize_text(phrase))
    if len(target) < 2:
        return False
    for start in range(len(words)):
        position, matched = start, 0
        while matched < len(target) and position < len(words):
            if words[position] == target[matched]:
                position, matched = position + 1, matched + 1
            elif matched and words[position] in allowed and words[position - 1] == target[matched - 1]:
                position += 1  # one filler word, never two in a row
            else:
                break
        if matched == len(target):
            return True
    return False


# Title segments end at a separator ("Software Engineer, Backend", "Engineer (Backend) - Payments").
_SEGMENT_SPLIT_RE = re.compile(r"\s[-–—|]\s|[,()\[\]:;]")


def names_inverted_phrase(text: str, phrase: str, trailing_words: Iterable[str] = ()) -> bool:
    """Match a role and its exact qualifier in inverted title order.

    A punctuation-delimited field can follow a main segment with the role noun at its end,
    as in "Senior Software Engineer, Backend". With "of", the main segment must contain just
    the role (plus optional level words) and the complete field, as in "Teacher of Physics".
    """
    target = _TITLE_WORD.findall(normalize_text(phrase))
    if len(target) < 2:
        return False
    segments = _SEGMENT_SPLIT_RE.split(normalize_text(text)[: _MAX_SPREAD_WORDS * 10], maxsplit=2)
    head = _TITLE_WORD.findall(segments[0])
    prepositional = "of" in head
    if len(segments) < 2 and not prepositional:
        return False
    trailing = {normalize_text(word) for word in trailing_words}
    if prepositional:
        split = head.index("of")
        role = [word for word in head[:split] if word == target[-1] or word not in trailing]
        if role == target[-1:] and head[split + 1:] == target[:-1]:
            return True
    if len(segments) < 2:
        return False
    while len(head) > 1 and head[-1] in trailing:
        head.pop()
    tail = _TITLE_WORD.findall(segments[1])
    return bool(head) and head[-1] == target[-1] and tail == target[:-1]


def matching_term_span(text: str, terms: Iterable[str], *, max_length: int) -> tuple[int, int] | None:
    """Return the first matching term's span in the original, unnormalized text."""
    folded = []
    original_offsets = []
    for offset, char in enumerate(text):
        for part in unicodedata.normalize("NFKD", char):
            if not unicodedata.combining(part):
                folded.append(part)
                original_offsets.append(offset)
    normalized = "".join(folded).lower()
    normalized_offsets = [offset for char, offset in zip(folded, original_offsets, strict=True) for _ in char.lower()]
    first: tuple[int, int] | None = None
    for term in terms:
        normalized_term = normalize_text(term.strip())
        if not normalized_term:
            continue
        for match in re.finditer(r"(?<!\w)" + re.escape(normalized_term) + r"(?!\w)", normalized):
            span = (normalized_offsets[match.start()], normalized_offsets[match.end() - 1] + 1)
            end = span[1]
            while end < len(text) and unicodedata.combining(text[end]):
                end += 1
            span = (span[0], end)
            if span[1] - span[0] > max_length:
                continue
            if first is None or span[0] < first[0]:
                first = span
            break
    return first


def extract_matching_evidence(text: str, terms: Iterable[str]) -> str:
    """Return a bounded source window containing an actual configured term."""
    # A term absent from the whole normalized text cannot match any sentence: drop it once up front, so
    # large term lists (closed-status phrases) do not cost one regex scan per term per sentence.
    normalized_text = normalize_text(text)
    terms = tuple(term for term in terms if normalize_text(term.strip()) in normalized_text)
    if not terms:
        return ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        sentence = sentence.strip()
        span = matching_term_span(sentence, terms, max_length=280)
        if span is None:
            continue
        _, end = span
        window = sentence[max(0, end - 280) : max(280, end)]
        if find_terms(window, terms):
            return window
    return ""


# Gendered and plural endings, replaced longest first so every form of one noun has the same stem:
# German -in/-innen (Entwicklerin, Ingenieurin), French -euse/-rice/-ière (développeuse, directrice, infirmière),
# Spanish and Portuguese -ora/-oras/-ores (desarrolladora), then a plural -s/-es and one final vowel
# (ingeniero/ingeniera/ingenieros, analista/analistas, nurse/nurses).
_GENDER_ENDINGS = (
    ("erinnen", "er"), ("eurinnen", "eur"), ("erin", "er"), ("eurin", "eur"), ("euses", "eur"), ("euse", "eur"),
    ("trici", "tor"), ("trice", "tor"), ("rices", "eur"), ("rice", "eur"), ("ieres", "ier"), ("iere", "ier"), ("oras", "or"), ("ores", "or"),
    ("ora", "or"),
)


def noun_stem(word: str) -> str:
    """One stem for the gender and plural forms of a role noun (accents folded)."""
    stem = normalize_text(word)
    for ending, replacement in _GENDER_ENDINGS:
        if stem.endswith(ending) and len(stem) - len(ending) >= 3:
            stem = stem[: -len(ending)] + replacement
            break
    else:
        if stem.endswith("s") and len(stem) > 4:
            stem = stem[:-1]
        if stem[-1:] in {"a", "e", "o"} and len(stem) > 4:
            stem = stem[:-1]
    # French -eur and Italian -tore/-trice meet the Spanish and English -or (directeur, direttore, director).
    return stem[:-3] + "or" if stem.endswith("eur") and len(stem) > 5 else stem
