"""Recognize source sentences that state work eligibility or workplace requirements."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.geo_eu import RESIDENCE_COUNTRIES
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
# Direct instructions may omit "candidate". Keep the location verb adjacent to the requirement so
# "you must help clients based in ..." does not become an applicant residence condition.
_REQUIRED_RESIDENCE = (
    r"\b(?:must|need to|have to|are required to) (?:currently |already )?"
    r"(?:live|reside|be based|be located) (?:in|within)\b"
)
_DIRECT_RESIDENCE = (rf"(?:^|\byou ){_REQUIRED_RESIDENCE}",)
_REQUIRED_RESIDENCE_RE = re.compile(_REQUIRED_RESIDENCE, re.IGNORECASE)
_EMPLOYER_PURPOSE = re.compile(
    r"\b(?:to|and|while) (?:support|assist|serve|"
    r"[a-z]{2,24} (?:with |for |alongside )?(?:our|their|its))\b", re.IGNORECASE,
)
_REMOTE = (
    (
        r"\b(?:only (?:from|within|in)|no geographic restrictions|solo desde|uniquement depuis|"
        r"(?:remote|available) (?:from|within|in) [^.!?\n]{1,60}\bonly)\b"
    ),
    r"\b(?:remote|remoto|teletravail|role|position|poste)\b",
)
_WORKSITE = (
    r"\b(?:offices?|oficina|oficinas|bureau|presencial\w*|hybride)\b",
    r"\b(?:attend|attendance|obligatori\w*|must|requires?|requiere|required|presence|hybride)\b",
    r"\b(?:attend|attendance|days?|day|jours?|dias?|asistencia|presencial\w*|presence|you|employees)\b",
)
_RULES = tuple(
    tuple(re.compile(term) for term in group) for group in (_VISA, _RESIDENCE, _DIRECT_RESIDENCE, _REMOTE, _WORKSITE)
)


def applicant_location_clause(sentence: str) -> str:
    """Isolate a residence condition from work for the employer, keeping the source quote intact elsewhere."""
    required = _REQUIRED_RESIDENCE_RE.search(sentence)
    if not required:
        return sentence
    # "To support our office in X, you must live in Y" and the opposite order both constrain Y.
    # A workplace inside the condition ("must be located in our warehouse in X") still counts.
    start = required.start() if _EMPLOYER_PURPOSE.match(sentence) else 0
    purpose = _EMPLOYER_PURPOSE.search(sentence, required.end())
    return sentence[start:purpose.start() if purpose else None].strip(" ,")


_RESIDENTS_ONLY = re.compile(
    r"(?:^|\b(?:role|position|job|vacancy|opening|applications?) (?:is |are )?)"
    r"(?:open|limited|restricted|available) to ([^\n;:!?]{1,96}) residents? only\b", re.IGNORECASE,
)
_RESIDENCE_SUBJECT = re.compile(r"\b(?:you|candidates?|applicants?|employees?)\s*$", re.IGNORECASE)
_RESIDENCE_LIST = re.compile(r"([,/&|]|\b(?:and|or)\b)", re.IGNORECASE)
_RESIDENCE_QUALIFIER = re.compile(r"(?:^(?:current|existing|legal|permanent) )|(?: (?:legal|permanent)$)")
_RESIDENCE_LANGUAGE = re.compile(r"\b(?:speaking|speakers?|fluent|bilingual|language)\b", re.IGNORECASE)


def _residence_places(text: str) -> str:
    """Map whole list entries in an explicit residents-only clause, retaining other place spellings."""
    if _RESIDENCE_LANGUAGE.search(text):
        return text
    parts = _RESIDENCE_LIST.split(text)
    for i in range(0, len(parts), 2):
        name = parts[i].strip()
        if country := RESIDENCE_COUNTRIES.get(_RESIDENCE_QUALIFIER.sub("", name.casefold())):
            parts[i] = parts[i].replace(name, country)
    return "".join(parts)


def applicant_residence_limits(sentences: Iterable[str]) -> list[str]:
    """Isolate explicit residence conditions, without the location of the customers a role supports."""
    limits = []
    for sentence in sentences:
        if match := _RESIDENTS_ONLY.search(sentence):
            limits.append(_residence_places(match[1]))
        elif required := _REQUIRED_RESIDENCE_RE.search(sentence):
            before = sentence[:required.start()].strip()
            if not before or _RESIDENCE_SUBJECT.search(before):
                limits.append(applicant_location_clause(sentence[required.start():]).rstrip(".!?"))
    return limits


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


# Sentences about where the company is, not where this job is ("In Europe, we have a presence in Dublin, ..., Spain",
# "we're expanding to help drivers in the UK and Spain", "Headquartered in Berlin"). A place they name is no
# eligibility evidence (A/B session fs1: both rows above were rated eligible for a profile in Spain from them).
# Each pattern is a closed phrase of bounded word alternatives; none names a place.
_COMPANY_PRESENCE_RE = re.compile(
    r"\b(?:we|it|the company|the group) (?:also |now |already )?(?:have|has) (?:an? )?"
    r"(?:strong |global |growing |local |international )?(?:presence|offices|hubs|operations|teams|entities) "
    r"(?:in|across)\b"
    r"|\bwith (?:an? )?(?:strong |global |growing )?(?:presence|offices|hubs|operations) (?:in|across)\b"
    r"|\b(?:expanding|expand|expanded|expands|expansion) (?:to|into|across)\b"
    r"|\bheadquartered in\b|\bheadquarters (?:are |is )?in\b"
    r"|\b(?:tenemos|con) (?:presencia|oficinas|sedes) en\b|\bsede (?:central |principal )?en\b"
    r"|\b(?:expandiendo|expandimos|expandirnos|expansion) (?:a|en|hacia|por)\b"
    r"|\b(?:standorte|buros|niederlassungen) in\b|\bprasenz in\b"
    r"|\bnous sommes presents (?:en|dans|a)\b|\bimplantes? (?:en|dans|a)\b"
)
# A sentence addressed to the applicant or about the role states where the job is, even with such a phrase
# ("you'll join our offices in Madrid as we expand to Portugal").
_ROLE_SENTENCE_RE = re.compile(
    r"\b(?:you|your|this role|the role|this position|the position|candidates?|applicants?"
    r"|tu|tus|puesto|candidat[oa]s?|ihr|sie|vous|votre|poste)\b"
)
# So does a clause saying where people may work, even after company background ("Headquartered in Berlin, employees
# can work remotely from anywhere in the EU", Codex review of #266).
_WORK_LOCATION_RE = re.compile(
    r"\b(?:can|may|will|are free to|are able to|is able to) (?:work|be based|be located|live|reside)\b"
    r"|\bwork(?:ing)? remotely (?:from|within|in|across)\b"
    r"|\b(?:pueden|puede|podras|podran) (?:trabajar|residir|vivir)\b"
    r"|\b(?:konnen|kann|darf|durfen) (?:von|aus|in) \w+ (?:arbeiten|remote)\b"
    r"|\b(?:peuvent|peut|pourrez) (?:travailler|resider|etre bases?)\b"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def is_company_presence(sentence: str) -> bool:
    """Whether ``sentence`` only tells where the company is present, not where this job may be done."""
    normalized = normalize_text(sentence).replace("’", "'")
    return bool(_COMPANY_PRESENCE_RE.search(normalized)) and not (
        _ROLE_SENTENCE_RE.search(normalized) or _WORK_LOCATION_RE.search(normalized))


def drop_company_presence(text: str) -> str:
    """``text`` without its company-presence sentences (``is_company_presence``), line breaks kept."""
    return "\n".join(
        " ".join(sentence for sentence in _SENTENCE_SPLIT_RE.split(line) if not is_company_presence(sentence))
        for line in str(text or "").split("\n")
    )
