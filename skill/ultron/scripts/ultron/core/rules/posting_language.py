"""What a posting's text tells about languages: the one it is written in and the passage that names another one.

These are hints for the agent that judges the posting, never a reason to reject it: ``language_requirements`` decides
the few wordings that are certain.
"""

from __future__ import annotations

import re
from collections import Counter

NAMES = {
    "da": "Danish", "de": "German", "en": "English", "es": "Spanish", "fr": "French", "it": "Italian", "nl": "Dutch",
    "pl": "Polish", "pt": "Portuguese", "sv": "Swedish",
}
# Frequent short words that the other languages do not share.
_COMMON = {
    "da": "og ikke til vi du som er af det din hos",
    "de": "und der die das mit für wir du sie ist eine oder deine",
    "en": "the and of to with you our we will for are your",
    "es": "los las una con para del que nuestro tu experiencia y el",
    "fr": "les des une vous nous avec pour est votre dans et au",
    "it": "di che per una gli della con il sei nostro alla è",
    "nl": "het een van je wij voor met zijn ons bij de niet",
    "pl": "i w z na do się oraz jest nasz dla praca lub",
    "pt": "uma com para os você nossa não do da em você são",
    "sv": "och att du vi som är för med din hos inte ett",
}
_WORDS = {code: frozenset(words.split()) for code, words in _COMMON.items()}
_NATIVE = {
    "da": "danish|dansk", "de": "german|deutsch|deutschkenntnisse|deutschkenntnissen|duits",
    "en": "english|englisch|englischkenntnisse|engels|inglés|anglais", "es": "spanish|español|castellano|spanisch",
    "fr": "french|français|französisch|frans|francés", "it": "italian|italiano|italienisch",
    "nl": "dutch|nederlands|nederlandse|niederländisch", "pl": "polish|polski|polnisch",
    "pt": "portuguese|português|portugués", "sv": "swedish|svenska",
}
_NAME = {code: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for code, words in _NATIVE.items()}
_SKILL = re.compile(
    r"\b(?:fluen|proficien|native|command|speak|spoken|written|writing|language|knowledge|beheers|vloeiend|taal|woord|"
    r"kenntnis|fließend|sprach|wort|nivel|idioma|courant|maîtris|langue|livello|[bc][12]\b)", re.IGNORECASE)
_MAX_CHARS = 30_000
_MIN_WORDS = 40
_AROUND = 45


def written_language(text: str) -> str:
    """The language code ``text`` is written in, or ``""`` when it is short or no language stands out."""
    words = re.findall(r"[^\W\d_]+", text[:_MAX_CHARS].casefold())
    if len(words) < _MIN_WORDS:
        return ""
    counts = Counter(words)
    scores = sorted(((sum(counts[word] for word in common), code) for code, common in _WORDS.items()), reverse=True)
    (best, code), (second, _other) = scores[:2]
    return code if best >= len(words) * 0.08 and best > second * 1.3 else ""


def language_passage(text: str, known: set[str]) -> str:
    """The first passage of ``text`` that speaks of the skill in a language outside ``known``, or ``""``."""
    text = " ".join(text[:_MAX_CHARS].split())
    found = []
    for code, pattern in _NAME.items():
        for match in () if code in known else pattern.finditer(text):
            start, end = max(0, match.start() - _AROUND), match.end() + _AROUND
            passage = text[start:end]
            if _SKILL.search(passage):
                found.append((match.start(), passage.strip()))
                break
    return min(found)[1] if found else ""
