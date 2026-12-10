"""Seniority levels read from experience requirements and level words, for senior and junior profiles."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ultron.core.rules.hard_filters_data import (
    HIGH_SENIORITY_IC_TERMS,
    SENIOR_REQUIRED_TERMS,
    STUDENT_LEVEL_TITLE_TERMS,
    STUDENT_LEVEL_TRIGGER_TERMS,
    STUDENT_PROGRAMME_ROLE_NOUNS,
    STUDENT_PROGRAMME_WORDS,
)
from ultron.core.rules.term_matching import find_terms, normalize_text, with_hyphen_space_variants
from ultron.core.rules.text_patterns import term_boundary_pattern

# A stated experience requirement: "3+ years", "3-5 years", "4 years", "2 to 4 años", "entre 3 y 5 años",
# "between 3 and 5 years".
_YEAR_COUNT = r"\d{1,2}(?:[.,]\d+)?"
_YEARS_REQUIREMENT_RE = re.compile(
    rf"(?<!\d[.,])(?<![\d\-–—])\b({_YEAR_COUNT})\s?"
    rf"(?:(\+)|\s?(?:-|–|—|to|a|y|and)\s?({_YEAR_COUNT}))?\+?\s+(?:years?|a[ñn]os)\b"
)


def asks_only_mid_level_years(text: str) -> bool:
    """True when every experience requirement in ``text`` is below senior level and there is at least one.

    Campaign E14: untitled "Data Engineer" and "Analytics Engineer" postings asking "3+ years" or "3-5 years" were
    shown as seniority-ambiguous to a senior profile because their bodies say "ownership" or "architecture"; 8 of
    the 18 unsure rows were such mid-level roles. "N years" or "N+ years" is mid-level up to 4, and a range is
    mid-level when it starts at 3 or less and ends at 6 or less.
    """
    found = False
    for match in _YEARS_REQUIREMENT_RE.finditer(text):
        low = _year_count(match.group(1))
        high = _year_count(match.group(3)) if match.group(3) else None
        if low == 0 or (high is not None and high <= low):
            continue  # not a requirement ("0 years", a malformed range)
        if (high is None and low >= 5) or (high is not None and (low > 3 or high > 6)):
            return False  # any senior-level count keeps the posting ambiguous, even out of context
        # A mid-level count settles nothing unless it is about experience ("founded 3 years ago" is not).
        found = found or _is_experience_context(text, match)
    return found


_EXPERIENCE_AFTER_RE = re.compile(r"\b(?:experience|exp|experiencia|professional|hands-on|working)\b")
_EXPERIENCE_BEFORE_RE = re.compile(r"\b(?:experience|experiencia)\b")


# "4+ years of backend engineering", "3-5 years of Python" (campaign C24): a minimum or a range of years "of" a
# field is an experience requirement; a bare count is not ("3 years of growth", Codex review of #210).
_YEARS_OF_RE = re.compile(r"\s+(?:of|de)\s+[a-z]")


def _is_experience_context(text: str, match: re.Match[str]) -> bool:
    if (match.group(2) or match.group(3)) and _YEARS_OF_RE.match(text, match.end()):
        return True
    return bool(_EXPERIENCE_AFTER_RE.search(text, match.end(), match.end() + 40)
                or _EXPERIENCE_BEFORE_RE.search(text, max(0, match.start() - 30), match.start()))


def _year_count(value: str) -> float:
    return float(value.replace(",", "."))


def max_experience_years(text: str) -> float | None:
    """The highest lower bound of the experience requirements in ``text`` ("3-5 years of experience" gives 3)."""
    requirements = (_year_count(match.group(1)) for match in _YEARS_REQUIREMENT_RE.finditer(text)
                    if _is_experience_context(text, match))
    return max((years for years in requirements if years > 0), default=None)


# Experienced and mid levels, in several languages, never junior: "Développeur Java confirmé", "Développeur/euse
# Expérimenté/e", "Développeur Expert", "Intermediate Backend Engineer", "Software Engineer Spec III" (campaign E15).
EXPERIENCED_LEVEL_TERMS = ("expert", "experto", "experta", "esperto", "confirme", "confirmee", "experimente",
                           "experimentee", "experimentado", "experimentada", "erfahren", "erfahrene", "erfahrener",
                           "ervaren", "sénior", "senior", "intermediate", "mid level", "mid-level", "advanced", "ii",
                           "iii", "iv")

# Level words of a profile that looks for early-career roles.
JUNIOR_LEVEL_TERMS = ("junior", "jr", "graduate", "new grad", "entry level", "entry-level", "early career", "trainee")


# Body wording that asks for an experienced engineer, in several languages: a junior profile does not fit it even when
# the title names no level (campaign C16: 11 of 16 invalid rows for a junior profile said "experiencia sólida",
# "Proven experience", "As a Senior Backend Engineer" or "mentor engineers" in a title-less posting).
EXPERIENCED_BODY_PHRASES = (
    "proven experience", "proven track record", "extensive experience", "solid experience", "strong experience",
    "you are an experienced", "you're an experienced", "looking for an experienced", "seeking an experienced",
    "as a senior", "mentor engineers", "mentoring engineers", "managing or mentoring", "mentor junior", "mentoring junior",
    "mentoring other", "leadership experience", "lead experience", "lead architecture", "set technical direction",
    "experiencia solida", "solida experiencia", "amplia experiencia", "experiencia demostrable",
    "experiencia demostrada", "experiencia contrastada", "experiencia comprovada", "solide experience",
    "experience significative", "fundierte erfahrung", "mehrjahrige erfahrung", "esperienza consolidata",
    "comprovada experiencia",
)

# Wording that opens a posting to early-career applicants, whatever else its body says ("all levels, from junior
# upwards", "Not a senior engineer yet? Apply anyway"). A bare "junior" is not enough: "you will mentor junior
# engineers" asks for an experienced applicant.
OPEN_TO_JUNIOR_TERMS = ("engineers at all levels", "candidates of all levels", "all experience levels",
                        "all levels of experience", "any experience level", "junior upwards", "from junior",
                        "not a senior engineer yet", "no experience required", "recent graduates", "new grads",
                        "graduates welcome", "graduate program", "graduate programme", "entry level", "entry-level",
                        "early career", "todos los niveles", "sin experiencia", "recien titulado", "recien titulada",
                        "recien graduado", "recien graduada",
                        # Campaign C25: "multiple roles and seniority levels", "hiring at all seniority levels",
                        # "We do not require any formal experience".
                        # A bare "all seniority levels" is not one: "mentor engineers across all seniority levels".
                        "roles and seniority levels", "hiring at all seniority levels", "hiring across all seniority levels",
                        # A waiver counts only when it is general, not for one skill ("formal experience with
                        # Kubernetes", Codex review of #211).
                        "open to all seniority levels", "do not require any formal experience, certifications",
                        "don't require any formal experience, certifications", "no formal experience required")


# Recognize denials within the invitation clause, without treating "not only entry-level" or the
# negation inside "no experience required" as a denial.
_INVITE_DENIED_BEFORE_RE = re.compile(
    r"\b(?:not|no|never|isn't|aren't|don't|doesn't|won't|cannot)[ \t]+"
    r"(?:(?:longer|currently|be|a|an|the|for|open|to|accept(?:ing)?|consider(?:ing)?|welcome|hire|hiring)[ \t]+){0,5}$"
)
_INVITE_DENIED_AFTER_RE = re.compile(
    r"(?:[ \t]+(?:applicants?|candidates?|engineers?))?[ \t]+"
    r"(?:(?:is|are|will|can|may)[ \t]+)?(?:not|never)[ \t]+(?:be[ \t]+)?"
    r"(?:considered|eligible|accepted|welcome(?:d)?|hired)\b"
)


def _junior_invitation(text: str, terms: Iterable[str]) -> bool | None:
    low = normalize_text(text).replace("\u2019", "'")
    denied = False
    for term in terms:
        for match in term_boundary_pattern(term).finditer(low):
            if not (
                _INVITE_DENIED_BEFORE_RE.search(low, max(0, match.start() - 70), match.start())
                or _INVITE_DENIED_AFTER_RE.match(low, match.end())
            ):
                return True
            denied = True
    return False if denied else None


# A sentence that marks a qualification as optional ("Solid experience with Django is a nice-to-have").
OPTIONAL_TERMS = ("nice to have", "nice-to-have", "a plus", "bonus", "preferred", "not a requirement", "not required",
                  "valorable", "deseable", "se valorara", "un plus", "von vorteil", "wunschenswert", "un atout")
_SENTENCE_RE = re.compile(r"[^.!?;\n]{1,2000}")


def asks_experienced_level(title: str, body: str) -> bool:
    """Whether a posting excludes early-career applicants or asks for experience without inviting juniors.

    Only a required qualification counts: a sentence that marks it optional ("a nice-to-have") is skipped.
    """
    text = f"{title}\n{body}"
    invitation = _junior_invitation(text, OPEN_TO_JUNIOR_TERMS)
    if invitation is not None:
        return not invitation
    return any(find_terms(sentence, EXPERIENCED_BODY_PHRASES) and not find_terms(sentence, OPTIONAL_TERMS)
               for sentence in _SENTENCE_RE.findall(text))


# A stated requirement of under two years, which a junior profile takes even without a level word.
# Body wording addressed to graduates ("new grads", "final-year students"); a bare "graduate" may be a degree.
GRADUATE_INVITE_TERMS = ("new grad", "new graduates", "recent grad", "recent grads", "recently graduated",
                         "final-year", "final year students", "titulados recientes", "recien titulados",
                         "recien graduados", "jeunes diplomes", "berufseinsteiger")
# A zero-year requirement ("0 years", "0+ years") or a zero-based range ("0-2 years", "0 – 1 años", "0 to 2 years"),
# which ``max_experience_years`` skips, or a one-year requirement in words.
_ZERO_BASED_RANGE_RE = re.compile(r"(?<!\d[.,])(?<![\d\-–—])0\s?(?:\+|(?:-|–|—|to|a|y|and)\s?[12])?\s+(?:years?|a[ñn]os)\b")
LOW_EXPERIENCE_TERMS = ("un ano de experiencia", "one year of experience")


def shows_early_career_signal(title: str, body: str) -> bool:
    """Whether a posting shows it may take an early-career applicant: a junior level in its title, wording that
    invites juniors or graduates, or an overall experience requirement under two years.

    A posting that asks for an experienced engineer (``asks_experienced_level``) or for two years or more anywhere
    shows none: "1 year of experience with Kubernetes" next to "5 years of professional experience" is no invitation,
    and graduate wording counts only after those checks ("graduates required" may name a degree).
    """
    if _junior_invitation(title, JUNIOR_LEVEL_TERMS):
        return True
    text = f"{title}\n{body}"
    invitation = _junior_invitation(text, OPEN_TO_JUNIOR_TERMS)
    if invitation is not None:
        return invitation
    if asks_experienced_level(title, body):
        return False
    years = max_experience_years(text.lower())
    if years is not None:
        return years < 2
    return bool(
        _junior_invitation(text, GRADUATE_INVITE_TERMS)
        or find_terms(text, LOW_EXPERIENCE_TERMS)
        or _ZERO_BASED_RANGE_RE.search(text.lower())
    )


# Mid levels a profile may target ("mid", "intermediate"): a profile naming one is not senior-only.
MID_LEVEL_TERMS = ("mid", "mid level", "mid-level", "intermediate", "middle", "regular", "ii", "iii")


def targets_senior_level(preferred_terms: Iterable[str]) -> bool:
    """True when the profile's preferred seniority terms name only senior levels (senior, staff, principal, lead).

    A profile that also wants junior or mid levels ("mid, senior") accepts mid-level postings (Codex review of #210).
    """
    text = " | ".join(preferred_terms)
    senior = find_terms(text, (*SENIOR_REQUIRED_TERMS, *HIGH_SENIORITY_IC_TERMS))
    return bool(senior) and not find_terms(text, (*JUNIOR_LEVEL_TERMS, *MID_LEVEL_TERMS))


def names_level_below_profile(title: str, preferred_terms: Iterable[str]) -> bool:
    """Whether ``title`` names an early-career level ("New Grad", "Junior", "Graduate") for a profile whose preferred
    seniority terms name a mid or senior level and no early-career one.

    A/B session fs2: "Software Engineer, New Grad - Frontend" reached the top 25 of a mid-level profile. A title that
    also names a mid or higher level ("Junior/Mid Developer", "Junior/Senior Developer") spans the profile's level and
    is not below it.
    """
    text = " | ".join(with_hyphen_space_variants(preferred_terms))
    other_levels = (*MID_LEVEL_TERMS, *EXPERIENCED_LEVEL_TERMS, *SENIOR_REQUIRED_TERMS, *HIGH_SENIORITY_IC_TERMS)
    if find_terms(text, JUNIOR_LEVEL_TERMS) or not find_terms(text, other_levels):
        return False
    title = normalize_text((title or "")[:_LEVEL_TITLE_CHARS])
    if find_terms(title, other_levels):
        return False
    return any(not _names_a_programme(match.group(), title[match.end():])
               for match in _EARLY_CAREER_TITLE_RE.finditer(title))


def targets_junior_level(preferred_terms: Iterable[str]) -> bool:
    """True when the profile's preferred seniority terms name only early-career levels.

    A profile that also wants senior or mid levels ("junior, senior") keeps the experience-based ambiguity.
    """
    text = " | ".join(preferred_terms)
    other_levels = (*SENIOR_REQUIRED_TERMS, *HIGH_SENIORITY_IC_TERMS, *EXPERIENCED_LEVEL_TERMS)
    return bool(find_terms(text, JUNIOR_LEVEL_TERMS)) and not find_terms(text, other_levels)


def junior_level_unsure(title: str, body: str, preferred: Iterable[str], excluded: Iterable[str]) -> bool:
    """For a junior profile, a title that names no level and a body that asks under 2 years leaves the level open.

    A body that asks for an experienced engineer (``asks_experienced_level``) closes it.

    Campaign E15: "Python Developer (Madrid)" and "Java Developer (Remoto)" were discarded as not junior because
    their titles carry no level word, although nothing in them asks for experience. The judge rated postings that
    ask 2 years or more as not junior.
    """
    level_words = (*preferred, *excluded, *SENIOR_REQUIRED_TERMS, *HIGH_SENIORITY_IC_TERMS, *EXPERIENCED_LEVEL_TERMS)
    if find_terms(title, level_words) or asks_experienced_level(title, body):
        return False
    years = max_experience_years(f"{title} {body}".lower())
    return years is None or years < 2


def is_mid_level_posting(title: str, body: str, senior_terms: Iterable[str]) -> bool:
    """Whether a posting fails a required senior level: its title names none of ``senior_terms`` and every
    experience requirement it states is mid-level ("3-5 years", "4+ years of backend engineering")."""
    if find_terms(title.lower(), tuple(term.lower() for term in senior_terms)):
        return False
    return asks_only_mid_level_years(f"{title}\n{body}".lower())


# The French and Dutch internship marker leads the title and is followed by a separator or a preposition
# ("Stage - Data Analyst", "Stage: ...", "Stage en finance", "Stage d'analyste", "Stage bij ..."). English
# occupations ("Stage Manager", "Stage Technician") are not internships.
_LEADING_STAGE = re.compile(
    r"\s*stages?(?:\s*[-–—:|(]|\s+(?:en|de|du|des|bij|in|op)\b|\s+d['’])", re.IGNORECASE
)
# A co-op (a student work placement) names the role after its field ("Supply Chain Co-op (Spring 2027)", A/B session
# ab-sc2), before a separator or the end of the title. A leading "Co-op" is more often a cooperative employer ("Co-op
# Store Manager"). Bounded and linear.
_TRAILING_CO_OP = re.compile(r"\sco-?ops?(?=\s*(?:$|[-–—:|,(/]))", re.IGNORECASE)
_MAX_TITLE_CHARS = 300
_PROGRAMME_TAIL = re.compile(r"\s*((?:programmes?|programs?|scheme)(?:\s*[-\u2013\u2014:|]\s*|\s+))?(\w+)")
# Trainee and graduate levels can name the programme in "Trainee Program Lead" or "Graduate Programme Coordinator".
# Require the programme noun so "Trainee Manager" still means a manager in training.
_PROGRAMME_ONLY_WITH_NOUN = frozenset({"trainee", "trainees", "graduate", "new grad"})


def _names_a_programme(term: str, rest: str) -> bool:
    """True when a programme word ("internship") is directly followed by a role that runs it ("coordinator")."""
    with_noun_only = term in _PROGRAMME_ONLY_WITH_NOUN
    if term not in STUDENT_PROGRAMME_WORDS and not with_noun_only:
        return False
    match = _PROGRAMME_TAIL.match(rest)
    if not match or (with_noun_only and not match.group(1)):
        return False
    return match.group(2) in STUDENT_PROGRAMME_ROLE_NOUNS


def names_excluded_student_level(title: str, excluded_terms: Iterable[str], role_terms: Iterable[str] = ()) -> bool:
    """Whether ``title`` names a student or internship level ("Praktikant:in", "Becario", "Stage - Finance", "Supply Chain Co-op") for a
    profile whose seniority ``excluded_terms`` exclude interns or students.

    A profile that targets such a role (``role_terms``: "stage manager", "internship advisor") never reads its own
    title as a student level.
    """
    if not any(normalize_text(term) in STUDENT_LEVEL_TRIGGER_TERMS for term in excluded_terms):
        return False
    title = title or ""
    student_roles = [term for term in role_terms if find_terms(term, (*STUDENT_LEVEL_TRIGGER_TERMS,))]
    if find_terms(title, student_roles):
        return False
    low = normalize_text(title)
    for term in find_terms(title, STUDENT_LEVEL_TITLE_TERMS):
        match = re.search(r"(?<!\w)" + re.escape(normalize_text(term)) + r"(?!\w)", low)
        # "Internship Coordinator", "Apprenticeship Programme Manager": a programme word directly followed by
        # the role that runs it names the programme, not the level. "Working Student Data Analyst - Reporting
        # Specialist" stays a student level.
        if match is None or not _names_a_programme(normalize_text(term), low[match.end():]):
            return True
    return bool(_LEADING_STAGE.match(title) or _TRAILING_CO_OP.search(title[:_MAX_TITLE_CHARS]))


# Title levels below senior ("Semi Senior" is a Spanish mid level, "Pleno" a Brazilian one). "Associate" only counts
# as a level before a role ("Associate Backend Engineer"), not before a management level or after "Senior"
# ("Associate Director", "Senior Associate").
BELOW_SENIOR_TITLE_TERMS = (
    "semi senior", "semi-senior", "semisenior", "semi sr", "semi-sr", "mid-level", "mid level", "midlevel",
    "intermediate", "pleno", "plena",
)
_ASSOCIATE_LEVEL_RE = re.compile(
    r"(?<!senior )(?<!sr )(?<!sr\. )\bassociate\b"
    r"(?! (?:director|principal|partner|vice|vp|manager|head|general|dean|professor|counsel|staff)\b)"
)
_BELOW_SENIOR_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(term) for term in sorted(BELOW_SENIOR_TITLE_TERMS, key=len, reverse=True))
    + r")(?!\w)"
)
_LEVEL_TITLE_CHARS = 200
_EARLY_CAREER_TITLE_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(term) for term in JUNIOR_LEVEL_TERMS) + r")(?!\w)"
)


def names_below_senior_level(title: str, preferred_terms: Iterable[str]) -> bool:
    """Whether ``title`` names a level below senior for a profile whose preferred terms target only senior levels
    (``targets_senior_level``). Session ab-bk1 sent "Semi Senior", "Intermediate", "Associate", "Mid-level" and
    "Pleno" backend roles of a senior profile to the agent, which dropped every one.

    A title that also names a preferred level once those words are left out ("Pleno/Senior", "Senior Compiler
    Engineer, Intermediate Representation") is not below senior, nor is a level the preferred terms name themselves.
    """
    preferred_terms = with_hyphen_space_variants(preferred_terms)
    if not targets_senior_level(preferred_terms):
        return False
    low = " ".join(normalize_text(title)[:_LEVEL_TITLE_CHARS].split())
    named = [*find_terms(low, BELOW_SENIOR_TITLE_TERMS), *(["associate"] if _ASSOCIATE_LEVEL_RE.search(low) else [])]
    # A level the profile itself prefers ("pleno, senior") is never below what it asks for (Codex review of #265).
    if not named or find_terms(" | ".join(preferred_terms), named):
        return False
    rest = _ASSOCIATE_LEVEL_RE.sub(" ", _BELOW_SENIOR_RE.sub(" ", low))
    return not find_terms(rest, preferred_terms)
