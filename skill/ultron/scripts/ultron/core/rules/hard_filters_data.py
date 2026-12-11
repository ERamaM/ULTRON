"""Static term tables shared by role-matching and hard-filtering rules."""

from __future__ import annotations

# Vocabulary and compiled signals shared by role matching and filtering policies.
DISALLOWED_TITLE_TERMS_SUBSTR = {"team lead", "tech lead", "senior lead"}
DISALLOWED_TITLE_TERMS_WB = {"head", "manager", "director", "vp"}
HIGH_SENIORITY_IC_TERMS = {"staff", "principal", "lead", "distinguished"}
ROLE_FAMILY_MANAGEMENT_TERMS_WB = {"head", "manager", "director", "vp"}
ROLE_FAMILY_NEGATIVE_TERMS_WB = {"recruiter", "sales", "account", "marketing", "finance", "legal", "hr"}
# Word-boundary matched: plain substring matching falsely hit "Internal Tools",
# "International", "postgraduate", "Sentry", etc. ("entry" with \b still matches
# "entry-level" / "entry level" because "-" and " " are non-word characters).
JUNIOR_TITLE_TERMS_WB = {"intern", "junior", "graduate", "entry"}
# Student and internship levels in titles (English, German, Dutch, French, Spanish, Portuguese). They only
# discard a posting for a profile whose ``seniority.excluded_terms`` names one of STUDENT_LEVEL_TRIGGER_TERMS.
# The Dutch and French "stage" is only read at the start of a title ("Stage Data Analyst"), never in
# "Early Stage".
STUDENT_LEVEL_TITLE_TERMS = (
    "intern", "interns", "internship", "working student", "student assistant", "werkstudent", "werkstudentin",
    "werkstudierende", "praktikant", "praktikantin", "praktikum", "pflichtpraktikum", "trainee", "apprentice",
    "apprenticeship", "azubi", "stagiair", "stagiaire", "afstudeerstage", "meewerkstage", "becario", "becaria",
    "practicas", "estagio", "estagiario", "estagiaria",
)
# Roles that run a student programme: after one of these nouns a student word names the programme
# ("Internship Coordinator", "Apprenticeship Programme Manager"), not the level of the role.
STUDENT_PROGRAMME_ROLE_NOUNS = (
    "coordinator", "manager", "lead", "officer", "recruiter", "specialist", "director", "advisor", "adviser",
    "partner", "administrator", "consultant", "head", "coach", "mentor",
)
# Student words that can name a programme ("Internship Coordinator"); "working student" or "trainee" never do.
STUDENT_PROGRAMME_WORDS = frozenset({
    "internship", "internships", "apprenticeship", "apprenticeships", "traineeship", "traineeships", "praktikum",
})
STUDENT_LEVEL_TRIGGER_TERMS = frozenset({*STUDENT_LEVEL_TITLE_TERMS, "student", "students", "stage"})
SENIOR_REQUIRED_TERMS = {"senior", "sr.", "sr "}
# Level words of a profile that targets management roles, and the levels above them, which such a profile reads as
# senior: a finance profile asking for "manager" and "head" discarded "Commercial Finance Director, EMEA" as not
# senior (live finance runs of 2026-12-10). Chief officer titles are left out.
MANAGEMENT_LEVEL_TERMS = frozenset({"manager", "head"})
ABOVE_MANAGER_LEVEL_TERMS = ("director", "vp", "vice president", "head")
DISALLOWED_REMOTE_TERMS = {
    "hybrid",
    "on-site",
    "onsite",
    "in-office",
    "office presence",
    "hibrid",
    "presencial",
    "en oficina",
}
CLOSED_STATUS_PHRASES = {
    "position filled",
    "the job you are trying to apply for has been filled",
    "job expired",
    "no longer accepting",
    "not accepting applications",
    "applications closed",
    "posting closed",
    "role closed",
    "oferta cerrada",
    "vacante cerrada",
    "plaza cubierta",
    "proceso cerrado",
    "proceso finalizado",
    "inscripcion cerrada",
    "ya no aceptamos solicitudes",
}


def _closed_posting_phrases() -> set[str]:
    """Explicit "this posting is filled / no longer available" phrases (EN, ES, DE, FR), accent-folded.

    Each phrase names the posting ("position", "oferta", "Stelle", "offre", ...) so open postings that use
    the same verbs ("the form has been filled", "die Stelle soll besetzt werden") never match.
    """
    phrases = {
        "deadline for applications has passed",
        "application deadline has passed",
        "applications deadline has passed",
        "no se admiten mas solicitudes",
        "no se admiten mas candidaturas",
        "no se aceptan mas solicitudes",
        "no se aceptan mas candidaturas",
        "este empleo ya no esta disponible",
    }
    for noun in ("position", "role", "job", "vacancy", "posting", "opening", "requisition", "job offer"):
        for state in (
            "has been filled", "has already been filled", "is no longer available", "is no longer active",
            "is closed", "is now closed", "has expired",
        ):
            phrases.add(f"{noun} {state}")
    for noun in ("oferta", "oferta de empleo", "vacante", "plaza", "puesto", "posicion"):
        for ending in ("a", "o"):
            phrases.update({
                f"{noun} esta cerrad{ending}", f"{noun} ha sido cubiert{ending}",
                f"{noun} ya ha sido cubiert{ending}", f"{noun} ya esta cubiert{ending}",
                f"{noun} ya no esta activ{ending}",  # Teamtailor: "La oferta de empleo ya no está activa"
            })
        phrases.add(f"{noun} ya no esta disponible")
    for noun in ("stelle", "position", "stellenanzeige", "stellenangebot", "anzeige"):
        for state in (
            "ist besetzt", "ist bereits besetzt", "ist leider bereits besetzt", "wurde besetzt",
            "wurde bereits besetzt", "ist nicht mehr verfugbar", "ist leider nicht mehr verfugbar",
        ):
            phrases.add(f"{noun} {state}")
    for noun in ("offre", "poste", "annonce", "offre d'emploi"):
        for state in (
            "n'est plus disponible", "n'est plus active", "est pourvu", "est pourvue", "est deja pourvu",
            "est deja pourvue", "a ete pourvu", "a ete pourvue",
        ):
            phrases.add(f"{noun} {state}")
    phrases |= _more_closed_posting_phrases()
    return phrases


def _more_closed_posting_phrases() -> set[str]:
    """Closed-posting phrases in Portuguese, Italian, Dutch, Polish and Indonesian (issue #178), accent-folded.

    Each names the posting, as above. ``normalize_text`` folds Polish "ń" to "n" but keeps "ł", so the phrases
    are written that way.
    """
    phrases = set()
    for noun in ("vaga", "oportunidade", "posicao", "oferta de emprego"):  # Portuguese
        for state in ("foi preenchida", "ja foi preenchida", "nao esta mais disponivel", "ja nao esta disponivel",
                      "esta encerrada", "foi encerrada"):
            phrases.add(f"{noun} {state}")
    for noun in ("posizione", "offerta", "annuncio", "offerta di lavoro"):  # Italian
        for state in ("non e piu disponibile", "e stata chiusa", "e chiusa", "e stata coperta", "e scaduta"):
            phrases.add(f"{noun} {state}")
    for noun in ("vacature", "functie"):  # Dutch
        for state in ("is vervuld", "is niet meer beschikbaar", "is gesloten", "is verlopen"):
            phrases.add(f"{noun} {state}")
    phrases |= {  # Polish
        "oferta wygasła", "ogłoszenie wygasło", "oferta jest nieaktualna", "ogłoszenie jest nieaktualne",
        "rekrutacja zakonczona", "rekrutacja została zakonczona",
    }
    for noun in ("lowongan", "lowongan ini", "posisi ini", "lowongan pekerjaan ini"):  # Indonesian
        for state in ("sudah ditutup", "telah ditutup", "sudah tidak tersedia", "tidak lagi tersedia",
                      "sudah kedaluwarsa", "telah kedaluwarsa", "telah berakhir"):
            phrases.add(f"{noun} {state}")
    return phrases


# One list for every closed-status check: the hard filters and the extractor's ``is_open_hint``.
CLOSED_STATUS_PHRASES |= _closed_posting_phrases()
# Agency boilerplate ("not accepting applications from recruitment agencies.") is not a closed posting.
# Conservative rule: an application-acceptance phrase is exempt only when a channel word ("from", "via",
# "through", "de"; never "by", as in "closed by the agency") is followed by a list made only of agency or
# recruiter terms, joined by commas/"and"/"or", and that list ends the sentence. Any other continuation
# ("... or individual applicants", "... and candidates must apply directly") keeps the phrase closed, which
# is the behavior without the exemption. Filled or closed postings ("position filled ...") are never exempt.
AGENCY_EXEMPTABLE_CLOSED_PHRASES = frozenset({
    "no longer accepting",
    "not accepting applications",
    "applications closed",
    "ya no aceptamos solicitudes",
    "no se admiten mas solicitudes",
    "no se admiten mas candidaturas",
    "no se aceptan mas solicitudes",
    "no se aceptan mas candidaturas",
})
_AGENCY_TERM = (
    r"(?:(?:external|third[- ]party|recruitment|staffing|unsolicited|recruiting|executive)\s+)*"
    r"(?:agenc\w*|recruiters?|headhunt\w*|(?:search|staffing|recruitment)\s+firms?)"
    r"(?:\s+de\s+(?:seleccion|reclutamiento|colocacion|empleo))?"
)
_AGENCY_LIST_SEPARATOR = r"(?:\s*,\s*(?:(?:and|or|y|o)\s+)?|\s+(?:and|or|y|o)\s+)"
# Up to three words before the channel word cover "applications or CVs from agencies".
CLOSED_STATUS_AGENCY_SUFFIX_PATTERN = (
    r"\s+(?:[\w-]+\s+){0,3}?(?:from|via|through|de)\s+(?:(?:the|las?|los)\s+)?"
    + _AGENCY_TERM + r"(?:" + _AGENCY_LIST_SEPARATOR + _AGENCY_TERM + r")*"
    + r"[ \t]*(?:[.!;]|\r?\n|$)"
)

LOCATION_CONTEXT_TERMS = {
    "remote",
    "location",
    "located",
    "based in",
    "eligible",
    "open to",
    "available in",
    "work from",
    "hiring in",
    "candidates in",
    "residents",
    "position",
    "role",
    "restricted to",
}
EXPLICIT_HIRING_SCOPE_TERMS = {
    "open to candidates in",
    "hiring in",
    "remote from",
    "eligible to work in",
    "must be located in",
    "candidates based in",
    "we can hire in",
    "restricted to",
}
INCIDENTAL_GEO_TERMS = {
    "offices in",
    "office in",
    "customers in",
    "clients in",
    "gdpr",
    "operations in",
    "entity in",
    "compliance in",
    "headquartered in",
    "headquarters in",
    "r&d hubs",
    "hubs across",
    "story began in",
    "founded in",
    # Where the team already works is a company fact, not who may apply (campaign E12: "we're fully remote and
    # have teammates across the U.S. & France" made a US-only posting remote_eu with high eligibility). Only
    # wordings about existing staff: "recruiting remote team members in Germany" is a hiring location.
    "teammates across",
    "team members across",
    "employees across",
    "colleagues across",
    "our teammates in",
    "our team members in",
    "our employees in",
    "our colleagues in",
}
GEO_BODY_CONTEXT_TERMS = {
    "location",
    "remote",
    "hiring",
    "eligible",
    "open to candidates",
    "candidates in",
    "right to work",
    "work arrangement",
    "working arrangement",
    "work model",
    "hybrid",
    "onsite",
    "on-site",
    "office",
    "in-person",
    "relocation",
}


REMOTE_HINT_TERMS = {
    "remote",
    "remoto",
    "work from home",
    "distributed team",
    # Work-arrangement phrasing is a remote hint; bare "distributed" ("distributed systems") is not.
    "distributed work",
    "distributed workforce",
    "distributed company",
    "distributed first",
    "distributed-first",
    "teletrabajo",
    "trabajo remoto",
    "en remoto",
    "trabajo a distancia",
}
# Words for working from home in the languages ULTRON searches in, beyond ``REMOTE_HINT_TERMS``. They do not make a
# posting remote; a page naming one is only not read as saying nothing about remote work (``stages.filter``). They
# are matched against accent-folded text ("télétravail" reads as "teletravail").
WORK_FROM_HOME_TERMS = (
    "homeoffice", "home office", "home-office", "home based", "home-based", "mobiles arbeiten", "mobile arbeit",
    "teletravail", "smart working", "lavoro agile", "trabalho remoto", "thuiswerken",
)
ONSITE_TERMS = {"on-site", "onsite", "in-office", "office presence", "in office"}
# ONSITE_TERMS match as whole terms; an office-suite product right after an "office" term on the same line
# ("in Office 365", "in Office applications", "in Office (Excel, Word)") is not a work mode. "on-site\nSuite 200"
# (an address) still counts, and so does "in office (2 days a week)".
ONSITE_TERM_PRODUCT_SUFFIX_PATTERN = (
    r"[ \t]*(?:365|suites?|applications?|apps?|tools?|programs?|packages?|products?|productivity|software"
    r"|\([ \t]*(?:ms\b|microsoft|excel|word|outlook|powerpoint|access|teams))\b"
)
ONSITE_BENEFIT_CONTEXT_TERMS = {
    "therapy",
    "counseling",
    "counselling",
    "mental health",
    "wellness",
    "childcare",
    "nursery",
    "nurseries",
    "gym",
    "gyms",
    "fitness",
    "catering",
    "cafeteria",
    "cafeterias",
    "meals",
    "lunch",
    "lunches",
    "massage",
    "massages",
    "parking",
    "perks",  # campaign E14: "onsite perks, including catered lunches" (Upstart)
}
ONSITE_NEGATION_TERMS = {
    "no on-site",
    "no onsite",
    "on-site optional",
    "onsite optional",
    "without on-site",
    "no office attendance",
    "office not required",
    "no in-office",
    # Cohere (campaign C21): "based remotely or from one of our office locations - no minimum in-office ...".
    "no minimum in-office",
    "no minimum office",
    "optional office",
    "office optional",
    "remote or in-office",
    "remote or onsite",
    "remote or on-site",
    "work from home or office",
    # A conditional work mode is no requirement: "En caso de requerir modalidad híbrida o presencial, serás informado".
    "en caso de requerir",
    "en caso de que se requiera",
    "caso seja necessario",
    # Spanish and Portuguese negations and remote alternatives of a work-mode label, on accent-folded text.
    "sin trabajo presencial",
    "sem trabalho presencial",
    "no es presencial",
    "nao e presencial",
    " o remot",
    " ou remot",
}
REMOTE_CONFLICT_NEGATION_TERMS = {
    "no relocation",
    "relocation not required",
    "without relocation",
    "office attendance not required",
    "in-person optional",
    "no in-person requirement",
    "no in person requirement",
    "office-first not required",
}
ONSITE_BODY_CONFLICT_TERMS = {
    "days per week",
    "days/week",
    "office days",
    "office attendance",
    "in-person required",
    "relocation required",
    "mandatory relocation",
    "must relocate",
    "office-first",
}
ONSITE_BODY_CONFLICT_PATTERNS = (
    r"\b\d+\s+days?\s*(?:/|per)\s*week\b",
    r"\b\d+\s+days?\s+in\s+office\b",
    r"\boffice\s+\d+\s+days?\b",
    # Part-time home working (one to four days) is a hybrid job: "the freedom to work from home two days a week".
    (
        r"\b(?:work(?:ing)?\s+from\s+home|wfh|work(?:ing)?\s+remotely)\s+(?:[1-4]|one|two|three|four)"
        r"\s+days?\s+(?:a|per)\s+week\b"
    ),
    r"\b(?:[1-4]|one|two|three|four)\s+days?\s+(?:a|per)\s+week\s+(?:from\s+home|remotely|in\s+(?:the\s+)?office)\b",
    r"\bin\s+(?:the\s+)?office\s+(?:[1-4]|one|two|three|four)\s+days?\s+(?:a|per)\s+week\b",
    # Spanish and Portuguese work-mode labels, read on accent-folded text (session ab-bk1: "Modalidad: Híbrida").
    r"\bmodalidade?(?: de (?:trabajo|trabalho))?\s*(?::\s*)?(?:hibrid[ao]|presencial)\b",
    r"\b(?:modelo|regime|regimen|esquema|formato|trabajo|trabalho)(?: de (?:trabajo|trabalho))? (?:hibrido|presencial)\b",
    r"\b100% presencial\b",
)
HYBRID_WORK_CONTEXT_TERMS = {
    "work arrangement",
    "working arrangement",
    "work model",
    "remote policy",
    "onsite",
    "on-site",
    "in-office",
    "in office",
    "office",
    "days per week",
    "week in office",
    "per week",
}
HYBRID_NEGATION_TERMS = {
    "not hybrid",
    "non-hybrid",
    "no hybrid",
    "without hybrid",
    "instead of hybrid",
    "optional hybrid",
    "hybrid optional",
    "remote or hybrid",
    "hybrid or remote",
}
HYBRID_TECH_CONTEXT_TERMS = ("hybrid cloud", "hybrid search", "hybrid ai",
                             "hybrid model architecture", "hybrid model training")
# Narrower context for "closed"/"expired": generic words like "hiring" made
# "recently closed funding round, we're hiring" kill live jobs.
CLOSED_STATUS_POSITION_CONTEXT_TERMS = {
    "position",
    "role",
    "posting",
    "application",
    "applications",
    "vacancy",
    "job",
}
CLOSED_STATUS_EXEMPT_TERMS = {
    "funding round",
    "round closed",
    "closed round",
    "deal",
    "deals",
    "closed-source",
    "closed source",
    "closed beta",
    "series",
}
ROLE_BRIDGE_TITLE_TERMS = {
    "software engineer",
    "platform engineer",
    "backend engineer",
    "data engineer",
    "systems engineer",
    "research engineer",
    "research scientist",
    "applied scientist",
    "data scientist",
    "infrastructure engineer",
}
# Generic words a title may insert inside a role term ("Backend Software Engineer" for "backend engineer").
ROLE_TERM_FILLER_WORDS = frozenset({"software"})
# Titles that name no field ("Member of Technical Staff, Agentic Environments" at AI labs, campaign C21): only
# the body tells the role, so one scoring in the gray zone with a profile signal goes to review.
FIELDLESS_TITLE_TERMS = ("member of technical staff", "technical staff", "research staff")
ROLE_NEGATIVE_BODY_TERMS = {
    "pipeline sales",
    "sales quota",
    "customer success",
    "marketing campaign",
    "paid media",
    "seo",
    "content marketing",
    "recruiting coordinator",
}

# Level words that never name a role family on their own ("Senior" in a target title, "lead" in "design lead").
ROLE_LEVEL_WORDS = frozenset({
    "senior", "sr", "staff", "principal", "lead", "distinguished", "junior", "jr", "mid", "level", "entry",
    "head", "chief", "intern", "trainee", "i", "ii", "iii", "iv",
})
# Prepositions that join a role to its field in Spanish, Portuguese and French titles ("analista de datos").
ROLE_FIELD_PREPOSITIONS = frozenset({"de", "del", "da", "do", "das", "dos", "des", "du"})
ROLE_FAMILY_PASS_SCORE = 2
ROLE_FAMILY_CLEAR_REJECT_SCORE = -2


STRONG_REMOTE_POSITIVE_TERMS = {
    "remote-first",
    "remote first",
    "remote friendly",
    "remote-friendly",
    "fully remote",
    "100% remote",
    "office optional",
    "office not required",
    "no office attendance",
    "100% remoto",
    "totalmente remoto",
    "100% teletrabajo",
    "teletrabajo completo",
}
