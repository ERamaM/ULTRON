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
    "es": "los las una con para del que nuestro tu experiencia y el la en por se",
    "fr": "les des une vous nous avec pour est votre dans et au",
    "it": "di che per una gli della con il sei nostro alla è",
    "nl": "het een van je wij voor met zijn ons bij niet op aan jij ook",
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
    r"kenntnis|fließend|sprach|wort|nivel|idioma|courant|maîtris|langue|livello|skill|communicat|vaardig|kommunikat|comunicaci|compéten|[bc][12]\b)", re.IGNORECASE)
# Words of a language menu as much as of a requirement: beside several language names they prove nothing.
_MENU = re.compile(r"\b(?:language|taal|sprach|idioma|langue)\w*", re.IGNORECASE)
_ASKED = re.compile(r"\b(?:requir|must|mandatory|essential|need|obligatori|imprescindible|erforderlich|vereist|exigé|richiest)", re.IGNORECASE)
_OTHERS = re.compile(r"\b(?:other|another|second|additional)\s(?:european\s|foreign\s)?languages?\b", re.IGNORECASE)
_MAX_CHARS = 30_000
_MIN_WORDS = 40
_PIECE_WORDS = 60
_MIN_SHARE = 0.2  # of the pieces, so one stray sentence does not name the language
_AROUND = 45


def written_language(text: str) -> str:
    """The language code ``text`` is written in, or ``""`` when it is short or no language stands out."""
    words = re.findall(r"[^\W\d_]+", text[:_MAX_CHARS].casefold())
    if len(words) < _MIN_WORDS:
        return ""
    # Piece by piece: a page's cookie notice and menu may be in another language than the posting.
    pieces = [words[start:start + _PIECE_WORDS] for start in range(0, len(words), _PIECE_WORDS)]
    if len(pieces) > 1 and len(pieces[-1]) < _MIN_WORDS:
        pieces.pop()
    found = Counter(code for piece in pieces if "cookies" not in piece and (code := _language_of(piece)))
    code, count = found.most_common(1)[0] if found else ("", 0)
    return code if count >= len(pieces) * _MIN_SHARE else _language_of(words)


def _language_of(words: list[str]) -> str:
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
            if _SKILL.search(passage) and not _is_menu(passage):
                found.append((match.start(), passage.strip()))
                break
    if match := _OTHERS.search(text):
        found.append((match.start(), text[max(0, match.start() - _AROUND):match.end() + _AROUND].strip()))
    return min(found)[1] if found else ""


def _is_menu(passage: str) -> bool:
    """Whether ``passage`` lists a site's languages rather than asking for one."""
    names = sum(bool(pattern.search(passage)) for pattern in _NAME.values())
    return names >= 3 and not _ASKED.search(passage) and not _SKILL.search(_MENU.sub(" ", passage))
