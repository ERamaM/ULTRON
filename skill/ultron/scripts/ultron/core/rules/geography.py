"""One source-grounded geography assessment shared by every pipeline gate.

European rules (``geo_eu``) only apply to profiles whose scope is European; ``geo_scope``
derives that scope once per profile and callers pass it down explicitly.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ultron.core.models import Eligibility, GeoScope, RemotePolicy
from ultron.core.rules import hard_filters_data as rules_data
from ultron.core.rules.city_countries import (
    CITY_COUNTRIES,
    STATE_COUNTRIES,
    coded_countries,
    region_code_countries,
    region_code_limit,
    region_code_readings,
)
from ultron.core.rules.constituent_countries import is_constituent_country, other_constituent
from ultron.core.rules.geo_eu import (
    EEA_NON_EU_COUNTRY_TERMS,
    EU_COUNTRY_TERMS,
    EU_SCOPE_TERMS,
    EUROPEAN_SCOPE_TOKENS,
    NON_EU_SCOPED_COUNTRY_TERMS,
    SPAIN_LOCALITY_TERMS,
    classify_eu_eligibility,
    classify_eu_remote_policy,
    has_region_red_flags,
    home_locality_signal_terms,
    home_locality_terms,
    reads_spain_as_home,
)
from ultron.core.rules.hard_filters_signals import has_remote_work_hint, title_states_remote
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.core.rules.text_patterns import contains_any_substring

__all__ = [
    "EUROPEAN_SCOPE_TOKENS",
    "GeoAssessment",
    "assess_geography",
    "build_geo_body_excerpt",
    "geo_scope",
    "home_locality_evidence",
    "is_european_scope",
    "location_scope",
    "scoped_eligibility_terms",
]


_GEO_EVIDENCE = (
    "location:", "this is a remote role", "right to work", "eligible to work",
    "required to be based", "must be based", "must reside", "must live in", "within commuting distance",
    "remote from", "home-based in", "home based in", "remote work is permitted",
)


def build_geo_body_excerpt(body_text: str, *, max_chars: int = 1200, prioritize: bool = False) -> str:
    """Extract the most geo-relevant section of body text up to ``max_chars``."""
    text = (body_text or "").strip()
    if not text:
        return ""
    normalized_max = max(250, int(max_chars))
    selected_lines: list[str] = []
    seen: set[str] = set()
    total = 0
    lines = re.split(r"[\r\n]+", text)
    if prioritize:
        lines = [sentence for line in lines for sentence in _SENTENCE_BOUNDARY.split(line)]
        lines.sort(key=lambda line: not contains_any_substring(line.lower(), _GEO_EVIDENCE))
    for raw_line in lines:
        line = " ".join(raw_line.split()).strip()
        if not line:
            continue
        low = line.lower()
        relevant = contains_any_substring(low, rules_data.GEO_BODY_CONTEXT_TERMS)
        if not relevant and not (prioritize and contains_any_substring(low, _GEO_EVIDENCE)):
            continue
        key = low
        if key in seen:
            continue
        seen.add(key)
        limit = min(400, normalized_max) if prioritize else 400
        chunk = line[:limit]
        extra = len(chunk) + (1 if selected_lines else 0)
        if selected_lines and total + extra > normalized_max:
            if prioritize:
                continue
            break
        selected_lines.append(chunk)
        total += extra
        if total >= normalized_max:
            break
    return "\n".join(selected_lines)


# Any EU or EEA member country (multi-word names such as "Czech Republic" included) names a European scope.
_EUROPEAN_COUNTRY_TERMS = tuple(sorted(EU_COUNTRY_TERMS | EEA_NON_EU_COUNTRY_TERMS | EU_SCOPE_TERMS))


def is_european_scope(target_regions: Iterable[str]) -> bool:
    """Return True if any target region token maps to a European scope."""
    regions = [str(region or "") for region in target_regions]
    return any(
        token in EUROPEAN_SCOPE_TOKENS
        for region in regions
        for token in re.findall(r"\w+", normalize_text(region))
    ) or any(find_terms(region, _EUROPEAN_COUNTRY_TERMS) for region in regions)


def location_scope(profile: Mapping[str, Any] | None) -> dict[str, tuple[str, ...]]:
    """``criteria.location_scope`` as ``preferred``/``eligibility_terms``/``excluded_terms`` tuples."""
    criteria = (profile or {}).get("criteria")
    raw = criteria.get("location_scope") if isinstance(criteria, Mapping) else None
    raw = raw if isinstance(raw, Mapping) else {}

    def _values(key: str) -> tuple[str, ...]:
        value = raw.get(key)
        if not isinstance(value, (list, tuple)):
            return ()
        return tuple(str(item).strip() for item in value if str(item or "").strip())

    return {key: _values(key) for key in ("preferred", "eligibility_terms", "excluded_terms")}


GENERIC_REGION_TOKENS = frozenset({"remote", "worldwide", "anywhere", "global"})
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])(?<!\b[A-Z]\.)(?<!\b(?:[Ss]t|[Mm]t|[Ff]t)\.) +(?=[A-Z])")


def scoped_eligibility_terms(profile: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Non-European eligibility terms: ``eligibility_terms`` plus the ``preferred`` regions.

    Preferred values are normalized and stripped of the generic tokens in
    ``GENERIC_REGION_TOKENS`` ("Remote LATAM" -> "latam"); a value left empty is dropped.
    """
    scope = location_scope(profile)
    terms = [normalize_text(term) for term in scope["eligibility_terms"]]
    for region in scope["preferred"]:
        words = [word for word in re.findall(r"\w+", normalize_text(region)) if word not in GENERIC_REGION_TOKENS]
        if words:
            terms.append(" ".join(words))
    return tuple(dict.fromkeys(term for term in terms if term))


def scoped_posting_eligibility(location: str, remote_text: str, body_text: str, terms: Iterable[str]) -> Eligibility | None:
    """Use structured location or geographic context for non-European profiles."""
    terms = tuple(terms)
    prose_terms = tuple(term for term in terms if term != "us")
    if find_terms(location, terms) or find_terms(remote_text, prose_terms):
        return "high"
    # Limit the context to the sentence that carries the geography signal.
    body_excerpt = build_geo_body_excerpt(_SENTENCE_BOUNDARY.sub("\n", body_text))
    # In prose, the lowercase pronoun "us" is not a country abbreviation.
    if "us" in terms and re.search(r"(?<!\w)US(?!\w)", f"{remote_text}\n{body_excerpt}"):
        return "high"
    return "high" if find_terms(body_excerpt, prose_terms) else None


# Regions that span several countries. A posting naming one is open beyond a single country, and a profile's
# preferred value naming one is a region, not a home country.
WIDE_REGION_WORDS = frozenset({
    "europe", "european", "europa", "eu", "ue", "eea", "emea", "schengen", "latam", "apac", "americas",
    "worldwide", "anywhere", "global", "international", "nordics", "dach", "benelux", "mundo",
})
WIDE_REGION_PHRASES = (
    "latin america", "america latina", "latinoamerica", "north america", "south america", "asia pacific",
    "any country", "european union", "european economic area", "cualquier pais",
)
# Countries a posting may restrict work to. EU and EEA members come from geo_eu; the rest are the other
# countries that commonly appear in a posting's location field.
COUNTRY_TERMS = tuple(sorted({
    *EU_COUNTRY_TERMS, *EEA_NON_EU_COUNTRY_TERMS, *NON_EU_SCOPED_COUNTRY_TERMS,
    "united kingdom", "uk", "switzerland", "united states", "usa", "canada", "brazil", "brasil", "mexico",
    "india", "australia", "new zealand", "japan", "singapore", "philippines", "ukraine", "serbia", "costa rica",
    # Campaign E15: on-site rows in these countries reached a Spanish profile's shortlist unlimited.
    "taiwan", "morocco", "azerbaijan", "russia", "china", "united arab emirates", "qatar", "pakistan", "tunisia",
    # Not "lebanon", "jordan" or "georgia": US towns and given names share them.
    "algeria", "kazakhstan", "armenia", "kuwait", "oman", "bahrain",
    # Campaign E16/C15: rescue slots went to on-site rows in Ecuador. Not "panama", "cuba", "bolivia" or
    # "puerto rico": US towns share the first three, and Puerto Rico is a US territory.
    "ecuador", "paraguay", "venezuela", "guatemala", "honduras", "el salvador", "nicaragua", "dominican republic",
    "albania", "moldova", "belarus", "bosnia and herzegovina", "north macedonia", "hong kong",
}))


# Spellings of one country: a profile that says "Brazil" is at home in a posting that says "Brasil".
COUNTRY_ALIASES = (
    ("united kingdom", "uk", "great britain", "england", "scotland", "wales"),
    ("united states", "usa", "us", "united states of america"),
    ("brazil", "brasil"),
    ("netherlands", "holland"),
    ("germany", "deutschland"),
    ("czech republic", "czechia"),
    ("norway", "norge"),
    ("turkey", "turkiye", "turquia"),
    ("south korea", "corea del sur"),
    ("saudi arabia", "arabia saudi", "arabia saudita"),
    ("malaysia", "malasia"),
    ("thailand", "tailandia"),
    ("south africa", "sudafrica"),
    ("egypt", "egipto"),
)
_COUNTRY_NAMES = frozenset(COUNTRY_TERMS) | {name for group in COUNTRY_ALIASES for name in group}


def _country_spellings(place: str) -> tuple[str, ...]:
    return next((group for group in COUNTRY_ALIASES if place in group), (place,))


# "global", "international" and "worldwide" in a body name a region only in a sentence about where people work or
# are hired from (``_WORK_PLACE_WORDS`` below: "a global remote role", "international applicants may apply"), and
# never when they directly modify a company noun: "the global economy", "our global support organization", "a
# global leader", "international clients", "Global Candidate Privacy Notice". A negated statement ("we are not
# hiring internationally") still opens the posting: a known limit. In a location field these words always name a
# region ("Remote, Global").
COMPANY_SCOPE_WORDS = frozenset({"global", "international"})
_SCOPE_WORD = re.compile(r"\b(?:global|international|worldwide)\b")
_WORD = re.compile(r"[a-z]+")
_COMPANY_NOUNS = frozenset({
    "economy", "leader", "leaders", "company", "companies", "brand", "brands", "business", "businesses",
    "organisation", "organisations", "organization", "organizations", "platform", "platforms", "team", "teams",
    "presence", "footprint", "network", "networks", "scale", "client", "clients", "customer", "customers",
    "market", "markets", "expansion", "community", "operations", "offices", "headquarters", "provider",
    "providers", "firm", "enterprise", "group", "distributed", "privacy", "notice", "policy", "reach", "impact",
    "partners", "portfolio", "supply", "chain", "player", "payments", "payouts",
})
# The scope word must modify the company noun directly: the noun is the next word ("global economy",
# "international clients") or follows one modifier inside the same noun phrase ("global support organization",
# "global payments platform"). A function or work-arrangement word in between ends the noun phrase, so
# "worldwide with our team" and "a global remote team" keep their scope.
_NOUN_PHRASE_BREAKERS = frozenset({
    "a", "an", "the", "our", "your", "their", "its", "this", "that", "we", "you", "and", "or", "but", "with",
    "to", "for", "in", "of", "on", "at", "by", "from", "as", "across", "within", "is", "are", "be", "remote",
    "remotely", "hybrid", "virtual", "flexible",
})
# Statements that open a posting without a wide-region word. "Globally" alone is an adverb ("monitor quality
# globally", "this role supports customers globally", "our offices are located globally"), so only hiring
# statements and statements of what the person may do ("can be executed globally") use it. Campaign C20: two
# remote roles listing four countries said "This role is remote and can be executed globally" and were dropped as
# limited to the last country listed.
_OPEN_SCOPE_PHRASES = (
    "no country restrictions", "no location restrictions", "without location restrictions",
    "without country restrictions", "anywhere in the world", "hire globally", "hiring globally",
    "hire internationally", "hiring internationally", "globally remote", "candidates globally",
    "applicants globally", "can be executed globally", "can be performed globally", "can be done globally",
    "can be based globally", "can be located globally", "can work globally", "is remote globally",
)


def _modifies_company_noun(following: list[str]) -> bool:
    """True when the words after a scope word make it a company description (see above)."""
    if not following:
        return False
    if following[0] in _COMPANY_NOUNS:
        return True
    return len(following) > 1 and following[0] not in _NOUN_PHRASE_BREAKERS and following[1] in _COMPANY_NOUNS


# A scope word in a body opens the posting only next to a word about where people work or are hired from ("remote
# worldwide", "hiring international candidates", "work from anywhere, global"). Company blurbs use them for
# everything else ("global B2C customers", "global inclusion", "international paid marketing budget", "global
# benefits"), which the closed noun list above could never cover (campaign E10: 13 single-country rows kept).
_WORK_PLACE_WORDS = frozenset({
    "remote", "remotely", "anywhere", "hire", "hires", "hiring", "candidate", "candidates", "applicant",
    "applicants", "location", "locations", "located", "based", "reside", "residing", "work", "working", "eligible",
    "relocation", "timezone", "timezones", "countries", "country", "application", "applications", "accept", "open",
    "position", "positions", "role", "roles", "job", "jobs", "available", "availability", "opening", "openings",
})
_CONTEXT_WORDS = 5


def _scope_word_opens(low: str, match: re.Match[str]) -> bool:
    """A scope word that does not describe the company and sits in a sentence about where people work."""
    window_end = match.end() + 80
    clause_end = _CLAUSE_BREAK.search(low, match.end(), window_end)  # the window stops at its sentence
    after = _WORD.findall(low, match.end(), clause_end.start() if clause_end else window_end)
    if _modifies_company_noun(after[:2]):
        return False
    window_start = max(0, match.start() - 80)
    clause_starts = [m.end() for m in _CLAUSE_BREAK.finditer(low, window_start, match.start())]
    before = _WORD.findall(low, clause_starts[-1] if clause_starts else window_start, match.start())
    return bool(_WORK_PLACE_WORDS.intersection(before[-_CONTEXT_WORDS:] + after[:_CONTEXT_WORDS]))


def _body_names_region(text: str) -> bool:
    """True when a body names a multi-country scope, not counting company descriptions (see above)."""
    low = normalize_text(text)
    for match in _SCOPE_WORD.finditer(low):
        if _scope_word_opens(low, match):
            return True
    if find_terms(low, _OPEN_SCOPE_PHRASES):
        return True
    return names_wide_region(_ANYWHERE_IN_PLACE.sub(" ", low), ignore=COMPANY_SCOPE_WORDS | {"worldwide"})


def names_wide_region(text: str, *, ignore: frozenset[str] = frozenset()) -> bool:
    """True when the text names a region that spans several countries ("Remote EU", "anywhere", "LATAM")."""
    low = normalize_text(text)
    return bool(find_terms(low, WIDE_REGION_WORDS - ignore) or find_terms(low, WIDE_REGION_PHRASES))


def profile_home_places(criteria: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The single countries or cities in ``location_scope.preferred`` ("Ireland", "Dublin"), without regions.

    A profile that names only regions ("Remote EU", "Remote LATAM") has no home place, and the
    country-restriction check below does not apply to it.
    """
    places: list[str] = []
    for region in location_scope({"criteria": criteria or {}})["preferred"]:
        words = [word for word in re.findall(r"\w+", normalize_text(region)) if word not in GENERIC_REGION_TOKENS]
        if words and not names_wide_region(" ".join(words)):
            places.append(" ".join(words))
    return tuple(dict.fromkeys((*places, *home_locality_terms(places))))


def open_region_includes(criteria: Mapping[str, Any] | None, country: str) -> bool:
    """Whether ``location_scope.preferred`` names a European region with no remote qualifier ("Europe", "EU")
    and ``country`` lies in Europe.

    Such a profile takes jobs anywhere in that region, moving if needed; "Remote EU" asks for remote work from home
    instead, so a job limited to another country is not open to it. Only European regions are read: a country
    outside the named region ("United States" for a "LATAM" profile) is never included.
    """
    if not find_terms(country, _EUROPEAN_COUNTRY_TERMS):
        return False
    for region in location_scope({"criteria": criteria or {}})["preferred"]:
        words = re.findall(r"\w+", normalize_text(region))
        if "remote" not in words and names_wide_region(" ".join(words)) and any(w in EUROPEAN_SCOPE_TOKENS for w in words):
            return True
    return False


def profile_home_country(criteria: Mapping[str, Any] | None) -> str | None:
    """The first single country among the profile's home places, else ``None`` (a profile naming only cities or regions)."""
    return next((place for place in profile_home_places(criteria) if place in _COUNTRY_NAMES), None)


def profile_home_countries(criteria: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Every spelling of the profile's home countries ("germany", "deutschland"), or ``()`` without one.

    Two-letter codes are left out: "us" is also a pronoun.
    """
    places = [place for place in profile_home_places(criteria) if place in _COUNTRY_NAMES]
    return tuple(dict.fromkeys(name for place in places for name in _country_spellings(place) if len(name) > 2))


_ANYWHERE_IN_PLACE = re.compile(r"\banywhere\s+in\s+(?:the\s+)?\w+")
# "Anywhere" before the place it ranges over ("Anywhere in France") opens no region in a location field: the place
# after it decides ("Anywhere in Europe" still names a region). "Anywhere in the world" keeps it. Linear.
_ANYWHERE_BEFORE_PLACE = re.compile(r"\banywhere(?=\s+in\s)(?!\s+in\s+the\s+world\b)")
# A standalone upper-case "US" names the United States ("US Remote", "US-SF"); lower-case "us" is a pronoun.
_US_CODE = re.compile(r"(?<![\w.])US(?![\w.])")
# Northern Ireland is in the United Kingdom, so it must not read as the home country of an Ireland profile.
_NORTHERN_IRELAND = re.compile(r"\bnorthern\s+ireland\b")
# A board tag joins its words in camel case ("#RemoteGermany", A/B session fs2): read as words ("Remote Germany").
_CAMEL_CASE_TAG = re.compile(r"#([A-Za-z]{1,60})")
_CAMEL_CASE_JOIN = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _place_text(text: str) -> str:
    """Normalized text with "US" spelled out, camel-case tags split into words and "Northern Ireland" read as the
    United Kingdom."""
    untagged = _CAMEL_CASE_TAG.sub(lambda match: _CAMEL_CASE_JOIN.sub(" ", match.group(1)), text or "")
    return _NORTHERN_IRELAND.sub("united kingdom", normalize_text(_US_CODE.sub("United States", untagged)))


def _names_home(text: str, homes: Iterable[str]) -> bool:
    """True when the text names a home place, read both as written and through ``_place_text``.

    The rewritten text catches "US" for a United States profile; the text as written keeps a home place the
    profile names itself ("Northern Ireland", "Belfast"). Only a plain "Ireland" home is not matched in the
    text as written, because "Northern Ireland" contains it.
    """
    homes = tuple(homes)
    as_written = tuple(home for home in homes if home != "ireland")
    return bool(find_terms(_place_text(text), homes) or find_terms(normalize_text(text or ""), as_written))


# US places that name no country. State and territory codes after a comma, at the end of a location part
# ("Austin, TX", "Lewes, DE 19958"), are matched as written: "Co. Meath" and "CO. WESTMEATH" are Irish counties.
# Most codes are also a country code ("CA" Canada, "DE" Germany, "AR" Argentina) or a region code elsewhere
# ("PR" Parana, "DC" Bogota, "MI" Milan, "WA" Western Australia), so they only count before a ZIP code, and never
# when that country is a home place. The codes below have no such double reading and count on their own.
_US_STATE_CODES_ALONE = frozenset({
    "AK", "FL", "GU", "HI", "IA", "KS", "ND", "NH", "NJ", "NM", "NY", "OH", "OK", "TX", "WI", "WV", "WY",
})
_US_STATE_CODES = _US_STATE_CODES_ALONE | frozenset({
    "AK", "AL", "AR", "AZ", "CA", "CO", "CT", "DC", "DE", "FL", "GA", "GU", "HI", "IA", "ID", "IL", "IN", "KS",
    "KY", "LA", "MA", "MD", "ME", "MI", "MN", "MO", "MS", "MT", "NC", "ND", "NE", "NH", "NJ", "NM", "NV", "NY",
    "OH", "OK", "OR", "PA", "PR", "RI", "SC", "SD", "TN", "TX", "UT", "VA", "VT", "WA", "WI", "WV", "WY",
})
_ISO_COUNTRY_OF_STATE_CODE = {
    "AL": "albania", "AR": "argentina", "AZ": "azerbaijan", "CA": "canada", "CO": "colombia", "DE": "germany",
    "GA": "gabon", "ID": "indonesia", "IL": "israel", "IN": "india", "KY": "cayman islands", "LA": "laos",
    "MA": "morocco", "MD": "moldova", "ME": "montenegro", "MN": "mongolia", "MO": "macao", "MS": "montserrat",
    "MT": "malta", "NC": "new caledonia", "NE": "niger", "PA": "panama", "SC": "seychelles", "SD": "sudan",
    "TN": "tunisia", "VA": "vatican city",
}
# Codes that are also a region of another country: Italian provinces ("Milano, MI 20121" has a five-digit postal
# code too), Brazilian states, Indian states, Bogota D.C. and Western Australia. Such a code
# never counts when that country is a home place.
_REGION_CODE_COUNTRIES: dict[str, frozenset[str]] = {
    code: frozenset(countries) for code, countries in {
        "AL": ("italy", "brazil", "brasil"), "AR": ("italy", "india"), "CA": ("italy",),
        "CO": ("italy",), "CT": ("italy",), "GA": ("india",), "MA": ("brazil", "brasil"),
        "ME": ("italy",), "MI": ("italy",), "MN": ("italy", "india"), "MO": ("italy",),
        "MS": ("italy", "brazil", "brasil"), "MT": ("italy", "brazil", "brasil"), "OR": ("italy", "india"),
        "PA": ("italy", "brazil", "brasil"), "PR": ("italy", "brazil", "brasil"), "RI": ("italy",),
        "SC": ("brazil", "brasil"), "TN": ("italy", "india"), "UT": ("india",), "VA": ("italy",),
        "VT": ("italy",), "DC": ("colombia",), "WA": ("australia",),
    }.items()
}
# Federations whose own states license professions: a "state licence" there is not US evidence.
_STATE_LICENSING_COUNTRIES = frozenset({"australia", "india", "nigeria", "malaysia"})
_US_STATE_CODE_AT_END = re.compile(r",\s*([A-Z]{2})(\s+\d{5}(?:-\d{4})?)?\s*(?=$|[;|/\n])", re.MULTILINE)
# State names at the end of a location part ("Memphis, Tennessee") or before "(Any City)". Left out: "Georgia"
# (also a country), a bare "Washington" (also a town in England), "Florida" (also a department of Uruguay) and
# "Montana" (also a province of Bulgaria). "Virginia, Co. Cavan" is an Irish town: a state name only counts after a
# comma.
US_STATE_NAMES = (
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
    "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma",
    "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah",
    "vermont", "virginia", "west virginia", "wisconsin", "wyoming", "washington state", "district of columbia",
)
_STATE_NAME = "|".join(re.escape(name) for name in sorted(US_STATE_NAMES, key=len, reverse=True))
_US_STATE_NAME_IN_PLACE = re.compile(
    rf",\s*(?:{_STATE_NAME})\s*(?=$|[;|/\n])|\b(?:{_STATE_NAME})\s*\(\s*any\s+city\s*\)", re.IGNORECASE | re.MULTILINE
)
# A licence issued by a US state counts only in an explicit requirement on the applicant:
# - "must hold an active Texas RN license", "required to have a valid state licensure";
# - "current appropriate state licensure", "active state license is required";
# - "licensed to practice in the state of Arizona", "eligible for licensure in New York".
# Anything else ("software to manage state licenses for our current customers", "maintain our state license
# database") never counts, and a negation in the same clause ("current state licensure is not required") blocks
# it. Each pattern is a sequence of literal alternatives, so matching stays linear.
_LICENCE_STATE = rf"(?:(?:{_STATE_NAME})\s)?"
# Every alternative needs state-specific evidence: a US state name or the word "state" ("must hold a valid
# nursing license" and "must have a license to drive" are not US evidence).
_LICENCE_STATE_EVIDENCE = rf"(?:(?:{_STATE_NAME})\s(?:state\s)?|state\s)"
_LICENCE_KIND = r"(?:(?:rn|nursing|professional)\s)?"
_LICENCE_NOUN = r"licen[cs](?:e|ure)\b"
_US_STATE_LICENCE_REQUIREMENT = re.compile(
    r"\b(?:must|required\sto)\s(?:hold|have|possess|maintain|obtain)\s(?:an?\s)?"
    rf"(?:(?:active|current|valid|unrestricted)\s)?{_LICENCE_STATE_EVIDENCE}{_LICENCE_KIND}{_LICENCE_NOUN}"
    rf"|\b(?:active|current|valid|unrestricted)\s(?:appropriate\s)?{_LICENCE_STATE}state\s{_LICENCE_KIND}"
    rf"{_LICENCE_NOUN}"
    rf"|\blicensed\s(?:to\spractice\s)?in\sthe\sstate\sof\s(?:{_STATE_NAME})\b"
    rf"|\beligible\sfor\s{_LICENCE_KIND}licensure\sin\s(?:the\sstate\sof\s)?(?:{_STATE_NAME})\b",
)
# Clause and sentence ends: single characters, no surrounding whitespace in the pattern, so splitting is linear.
_CLAUSE_BREAK = re.compile(r"[.;!?\n•·▪●]")
# Every body path reads at most this many characters, with runs of horizontal whitespace collapsed.
_MAX_BODY_CHARS = 30_000
_HORIZONTAL_SPACE = re.compile(r"[^\S\n]+")


def _bounded_body(text: str) -> str:
    return _HORIZONTAL_SPACE.sub(" ", (text or "")[:_MAX_BODY_CHARS])


# A negation or a preference in the clause blocks a licence match: "not required", "optional", "a plus".
_NEGATION_WORDS = frozenset({"no", "not", "never", "without", "cannot", "unable", "none"})
_PREFERENCE_WORDS = frozenset({
    "optional", "preferred", "desirable", "desired", "plus", "advantage", "advantageous", "beneficial", "bonus",
    "ideally", "preferably", "nice",
})


def _requires_us_state_licence(body_text: str) -> bool:
    """True when the body requires the applicant to hold or be eligible for a US state licence (see above)."""
    for clause in _CLAUSE_BREAK.split(normalize_text(body_text).replace("’", "'")):
        words = clause.split()
        tokens = set(_WORD.findall(clause))
        if (_NEGATION_WORDS | _PREFERENCE_WORDS) & tokens or any(word.endswith("n't") for word in words):
            continue
        if _US_STATE_LICENCE_REQUIREMENT.search(" ".join(words)):
            return True
    return False


# US payroll benefits, or a dollar salary range not marked as another dollar ("$100,000 - $110,000", "$150,000 -
# $190,000 OTE"): campaign E13, "Remote" customer-success roles at Doppel, Spring Health and Northbeam were shown
# to an EU profile as unsure rows.
_US_BENEFIT = re.compile(r"\b401\s?\(?k\)?|\bHSA\b|\bFSA\b")
_DOLLAR_RANGE = re.compile(r"\$\s?\d{2,3},\d{3}(?:\.\d{2})?\s?(?:-|–|to)\s?\$?\s?\d{2,3},\d{3}(?:\.\d{2})?(?![\w$])")
_OTHER_DOLLAR = re.compile(r"\s?(?:CAD|AUD|NZD|SGD|HKD|C\$|A\$)\b")
# The same currency marks before the range: "CAD $100,000 - $120,000", "C$100,000 - $120,000".
_OTHER_DOLLAR_BEFORE = re.compile(r"(?:\b(?:CAD|AUD|NZD|SGD|HKD)\s?|\b(?:C|A|NZ|S|HK))$")
# Homes whose own dollar or benefit words read like these: their postings are never read as US payroll.
_DOLLAR_HOMES = frozenset({"united states", "canada", "australia", "new zealand", "singapore", "hong kong"})


def _has_us_payroll_signal(body_text: str) -> bool:
    """True when the body offers US payroll benefits or a US-dollar salary range (see above)."""
    if _US_BENEFIT.search(body_text):
        return True
    return any(
        not _OTHER_DOLLAR.match(body_text, match.end())
        and not _OTHER_DOLLAR_BEFORE.search(body_text, max(0, match.start() - 5), match.start())
        and _is_pay_range(body_text, match)
        for match in _DOLLAR_RANGE.finditer(body_text)
    )


# A dollar range is pay only with pay words around it: "annual contract values of $100,000 - $200,000" is not.
_PAY_CONTEXT_BEFORE = re.compile(r"\b(?:salary|compensation|pay|base|wages?|earnings|OTE)\b", re.IGNORECASE)
_PAY_CONTEXT_AFTER = re.compile(r"\s?(?:USD\b|OTE\b|\+\s?(?:bonus|equity)|(?:base|salary)\b)", re.IGNORECASE)


def _is_pay_range(body_text: str, match: re.Match[str]) -> bool:
    return bool(_PAY_CONTEXT_BEFORE.search(body_text, max(0, match.start() - 60), match.start())
                or _PAY_CONTEXT_AFTER.match(body_text, match.end()))


def _names_us_place(fields: str, body_text: str, homes: Iterable[str]) -> bool:
    """True when the location fields, US payroll in the body or a state-licence requirement place a posting in the US."""
    homes = set(homes)
    for match in _US_STATE_CODE_AT_END.finditer(fields):
        code, zip_code = match.group(1), match.group(2)
        if code in _US_STATE_CODES_ALONE:
            return True
        other_uses = {_ISO_COUNTRY_OF_STATE_CODE.get(code), *_REGION_CODE_COUNTRIES.get(code, ())}
        if zip_code and code in _US_STATE_CODES and not other_uses & homes:
            return True
    if _US_STATE_NAME_IN_PLACE.search(fields):
        return True
    if not _DOLLAR_HOMES & homes and _has_us_payroll_signal(body_text):
        return True
    return not _STATE_LICENSING_COUNTRIES & homes and _requires_us_state_licence(body_text)


def _home_terms(criteria: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The profile's home places with every spelling of its home countries, or ``()`` without a home country."""
    places = profile_home_places(criteria)
    countries = [spelling for place in places if place in _COUNTRY_NAMES for spelling in _country_spellings(place)]
    if not countries:
        return ()
    extra = [normalize_text(term) for term in location_scope({"criteria": criteria or {}})["eligibility_terms"]]
    # Eligibility terms are read through the alias table too: "us" or "usa" makes "united states" a home.
    extra_countries = [spelling for term in extra if term in _COUNTRY_NAMES for spelling in _country_spellings(term)]
    return (*places, *countries, *extra_countries)


def names_home_place(location: str, remote_text: str, criteria: Mapping[str, Any] | None) -> bool:
    """Whether the structured location fields name one of the profile's home places ("Madrid | ES").

    A profile that names only cities ("Dublin") still has those as homes here, although no home country is known.
    """
    homes = _home_terms(criteria) or profile_home_places(criteria)
    return bool(homes) and _names_home(f"{location}\n{remote_text}", homes)


# Wide regions that hold no European country: a posting open across one of them is not open to a European home.
_REGIONS_OUTSIDE_EUROPE = frozenset({
    "latam", "latin america", "america latina", "latinoamerica", "apac", "asia pacific", "north america",
    "south america", "americas",
})


def _regions_exclude_homes(text: str, homes: Iterable[str]) -> bool:
    """Whether every wide region the fields name lies outside Europe while every home place is in Europe.

    Campaign C20: "LatAm, North Macedonia, Portugal, Serbia" reached a European profile's results, because naming
    LatAm counted as a region that may hold the home. A home outside Europe ("Brazil", or the city "São Paulo"
    next to a European country) or one whose country is unknown is never read this way: the region may hold it.
    """
    regions = [*find_terms(text, WIDE_REGION_WORDS), *find_terms(text, WIDE_REGION_PHRASES)]
    return bool(regions) and all(region in _REGIONS_OUTSIDE_EUROPE for region in regions) and all(
        _home_in_europe(home) for home in homes)


def _european_scope_entry(entry: str) -> bool:
    """A ``location_scope.preferred`` entry naming a European region, country or city ("Remote EU", "Ireland")."""
    return is_european_scope((entry,)) or _home_in_europe(normalize_text(entry))


def names_only_regions_outside_scope(location: str, remote_text: str, criteria: Mapping[str, Any] | None) -> bool:
    """Whether the location fields name only wide regions outside Europe ("Home Based - Americas", "APAC") for a
    profile whose every preferred place is European and whose eligibility terms name none of those regions.

    "Global" and its kin do not open such a field ("Global - Remote North America"): the narrower region says where
    the hire works. A field that also names a country, a home place or a European region is not read this way.
    """
    scope = location_scope({"criteria": criteria or {}})
    if not scope["preferred"] or not all(_european_scope_entry(entry) for entry in scope["preferred"]):
        return False
    text = _place_text(f"{location or ''}\n{remote_text or ''}")
    if find_terms(text, COUNTRY_TERMS) or names_home_place(location, remote_text, criteria):
        return False
    regions = [*find_terms(text, WIDE_REGION_WORDS - _LOOSE_REGION_WORDS - GENERIC_REGION_TOKENS),
               *find_terms(text, WIDE_REGION_PHRASES)]
    accepted = {normalize_text(term) for term in scope["eligibility_terms"]}
    return bool(regions) and all(region in _REGIONS_OUTSIDE_EUROPE and region not in accepted for region in regions)


def _home_in_europe(home: str) -> bool:
    """A home country or locality known to be European; a city resolves through the major-city table."""
    if home in SPAIN_LOCALITY_TERMS or find_terms(home, _EUROPEAN_COUNTRY_TERMS):
        return True
    return CITY_COUNTRIES.get(normalize_text(home)) in _EUROPEAN_COUNTRIES


def other_country_restriction(
    location: str, remote_text: str, criteria: Mapping[str, Any] | None, body_text: str = "",
    *, remote_job: bool = True, body_lifts: bool = True,
) -> str | None:
    """The country a posting is limited to when it is none of the profile's home places, else ``None``.

    The country comes from the structured location and remote fields ("Remote - Netherlands", "Lyon, France").
    A posting is not limited when those fields also name a home place ("Germany, Ireland or Portugal") or a
    multi-country region ("Remote EU, Germany preferred"), or when the body does
    ("work remotely from anywhere in Ireland", "hiring across the EU"): when in doubt, nothing is limited.
    "Anywhere in the Netherlands" still names one country, in the fields or the body, so it does not count as a
    region, and "global" or "international" in the body do not count inside a closed list of company descriptions
    ("our global platform", "international clients"); elsewhere they still name a region.
    The body is only read for a remote job (``remote_job``): an on-site or hybrid job is done at its location,
    whatever regions the company blurb names.
    A US place that names no country ("Austin, TX", "Nebraska (Any City)") or a US state licence in the body of
    any job ("current state licensure") limits the posting to the United States, unless that is a home.
    ``body_lifts=False`` keeps the body from lifting a limit (a home or region it names), while it still adds
    one (a US place or licence): finalize uses it for a row the agent read and left unsure.
    """
    homes = _home_terms(criteria)
    if not homes:  # only cities ("Dublin") or regions: the home country is not known, so nothing is limited
        return None
    fields = f"{location}\n{remote_text}"
    scope = location_scope({"criteria": criteria or {}})
    # "Cardigan, Wales, UK" for a profile in England: every spelling of the state is a home, so this comes first.
    places = location or remote_text  # a work-mode field ("On-site") names no place
    if not remote_job and (part := other_constituent(places, scope["preferred"], scope["eligibility_terms"])):
        return part
    text = _place_text(fields)
    regions = _ANYWHERE_BEFORE_PLACE.sub(" ", text)
    if (names_wide_region(regions) and not _regions_exclude_homes(regions, homes)) or _names_home(fields, homes):
        return None
    body_text = _bounded_body(body_text)
    excerpt = _place_text(body_text) if remote_job else ""
    if body_lifts and ((remote_job and _names_home(body_text, homes)) or _body_names_region(excerpt)):
        return None
    named = find_terms(text, COUNTRY_TERMS)
    if named:
        return named[0]
    if _US_CODE_IN_FIELDS.search(fields) or _names_us_place(fields, body_text, homes):
        # A US place ("Paris, TX") is never read as the foreign city of the same name.
        return None if "united states" in homes else "united states"
    home_places = {normalize_text(place) for place in homes}
    if coded := coded_countries(fields):  # "Mohali, IND"; a home city also listed ("Mohali, IND; Porto") lifts it
        named = set(coded) | set(_bare_city_countries(fields))
        return None if named & home_places else coded[0]
    # "Buderim, QLD", "WA-Murdoch": a state or province code limits the field unless a reading of it (or a city the
    # field lists) is a home place; then no city may limit it either ("Brisbane; Seattle, WA" for a US profile).
    if region_code_readings(fields):
        return region_code_limit(fields, home_places, set(_bare_city_countries(fields)))
    return _city_country(fields, homes, remote_job=remote_job)


# A location field that names this many countries, or says it covers more ("& 13 other countries", "Multiple
# Locations"), is a list of places an employer hires in, not a limit to one country.
_OPEN_LIST_MIN_COUNTRIES = 4
_MORE_PLACES_RE = re.compile(r"\bother\s+(?:countries|locations)\b|\bmultiple\s+(?:countries|locations)\b", re.IGNORECASE)


def listed_countries(location: str, remote_text: str = "") -> frozenset[str]:
    """The distinct countries the location fields name, one spelling each ("Czech Republic (Czechia)" is one),
    including the country of a list entry that is a bare major city ("Canada; Paris" names France too)."""
    fields = f"{location or ''}\n{remote_text or ''}"
    named = {_country_spellings(term)[0] for term in find_terms(_place_text(fields), COUNTRY_TERMS)}
    named.update(_bare_city_countries(fields))
    named.update(coded_countries(fields))
    named.update(region_code_countries(fields))
    return frozenset(named)


def home_match_rank(location: str, title: str, criteria: Mapping[str, Any] | None) -> tuple[int, int, int]:
    """How well one copy of a posting matches the profile's homes, lower is better.

    In order: whether the location names a home place, whether its first (primary) entry does, and how many
    countries that are no home the location and title name. Of the copies "Remote - Germany" (location "Germany")
    and "Remote - Austria" (location "Germany; Austria"), the Germany copy ranks first for a Germany profile.
    """
    first = _PLACE_LIST_SPLIT.split(location or "", maxsplit=1)[0]
    foreign = [country for country in listed_countries(location, title) if not names_home_place(country, "", criteria)]
    return (int(not names_home_place(location, "", criteria)), int(not names_home_place(first, "", criteria)),
            len(foreign))


def names_open_country_list(location: str, remote_text: str = "") -> bool:
    """Whether the location fields list many countries or say there are more ("& 13 other countries")."""
    if _MORE_PLACES_RE.search(f"{location or ''}\n{remote_text or ''}"):
        return True
    return len(listed_countries(location, remote_text)) >= _OPEN_LIST_MIN_COUNTRIES


# A sentence about where the hire may work ("This role can be based remotely within the EU", "open to candidates
# in Spain"), unlike a company blurb ("a globally distributed team", "clients worldwide").
_ELIGIBILITY_SENTENCE_RE = re.compile(
    r"\b(?:can|may|could)\s+be\s+(?:based|located)\b|\bwork\s+remotely\s+from\b"
    r"|\bopen\s+to\s+(?:candidates|applicants)\b|\b(?:candidates|applicants)\s+(?:based|located)\b",
    re.IGNORECASE,
)
# "anywhere in the UK" names one country: these words open a region only on their own.
_LOOSE_REGION_WORDS = frozenset({"anywhere", "global", "international"})
# A sentence leaving the choice of place to the hire ("Fully remote team - choose where you live", "so you can work
# from wherever you feel most comfortable") is open unless it names a country outside the profile's homes ("work
# from wherever you like in Germany"). Campaigns C26 and C27: such postings were dropped as limited to the country
# of a per-country location field ("Munich | Germany", "Germany (Remote)").
# The hire must be the subject ("you"): "our platform lets customers work from wherever they want" describes a
# product, not the job.
_FREE_PLACE_RE = re.compile(
    r"\bchoose\s+where\s+you\s+live\b|\byou\s+(?:can|may|could)\s+(?:work|live)\s+from\s+wherever\b"
    r"|\byou\s+(?:can|may|could)\s+live\s+wherever\b", re.IGNORECASE
)
# Every country spelling, aliases included ("England"), except the pronoun-like "us": ``_place_text`` already spells
# out an upper-case "US".
_FREE_PLACE_COUNTRY_TERMS = tuple(sorted(_COUNTRY_NAMES - {"us"}))


def body_states_open_eligibility(body_text: str, criteria: Mapping[str, Any] | None) -> bool:
    """Whether the body says the hire may work worldwide ("can be executed globally", "choose where you live"), or a
    sentence of it says they may work in a wide region or one of the profile's homes."""
    body = _bounded_body(body_text)
    if find_terms(_place_text(body), _OPEN_SCOPE_PHRASES):
        return True
    homes = _home_terms(criteria)
    for sentence in _SENTENCE_BOUNDARY.sub("\n", body).splitlines():
        free_place = bool(_FREE_PLACE_RE.search(sentence))
        if not (free_place or _ELIGIBILITY_SENTENCE_RE.search(sentence)):
            continue
        place = _place_text(sentence)
        if homes and _names_home(sentence, homes):
            return True
        # A free-place sentence naming another country is limited to it, whatever region the sentence also names
        # ("Our team operates across Europe, but you can work from wherever you like in Germany").
        if free_place and find_terms(place, _FREE_PLACE_COUNTRY_TERMS):
            continue
        if free_place or names_wide_region(place, ignore=_LOOSE_REGION_WORDS):
            return True
    return False


def restricted_countries_label(limited_to: str, location: str, remote_text: str = "") -> str:
    """Every country a limited posting's location fields name, sorted and comma-joined ("portugal, united kingdom"),
    not only the one ``other_country_restriction`` returned."""
    if is_constituent_country(limited_to):  # "wales", not the state every spelling of it names
        return limited_to
    countries = {_country_spellings(limited_to)[0], *listed_countries(location, remote_text)}
    return ", ".join(sorted(countries))


# "US - Remote", "Remote, US", "Remote (US)": the upper-case code in a location field, never the pronoun "us".
_US_CODE_IN_FIELDS = re.compile(r"(?<![\w.])US(?![\w.])")
_NORTH_AMERICA_RE = re.compile(r"\bnorth\s+america\b", re.IGNORECASE)
_EUROPEAN_COUNTRIES = frozenset({*EU_COUNTRY_TERMS, *EEA_NON_EU_COUNTRY_TERMS, "united kingdom", "switzerland"})
# A European city in the same fields ("Berlin | US", "Amsterdam | US") means the posting is not US-only.
_EUROPEAN_CITIES = (*(city for city, country in CITY_COUNTRIES.items() if country in _EUROPEAN_COUNTRIES),
                    *SPAIN_LOCALITY_TERMS)
_WIDE_SCOPE_TERMS = (*EUROPEAN_SCOPE_TOKENS, *_EUROPEAN_COUNTRIES, *EU_SCOPE_TERMS, *_EUROPEAN_CITIES,
                     "worldwide", "global", "anywhere")


def fields_limited_outside_europe(location: str, remote_text: str, body_text: str = "") -> bool:
    """True when the location fields name only the United States or North America ("US - Remote").

    Campaign E12: "US - Remote" and "Remote - North America" postings reached a Portugal profile's queue as
    heuristic keeps. The upper-case code is never the pronoun; a field that also names Europe, a European country
    or city, or a worldwide scope is not limited, nor is a posting whose body names a multi-country scope where
    people work ("This role is remote worldwide"), read as ``other_country_restriction`` reads it.
    """
    fields = f"{location or ''}\n{remote_text or ''}"
    if not (_US_CODE_IN_FIELDS.search(fields) or _NORTH_AMERICA_RE.search(fields)):
        return False
    if find_terms(normalize_text(fields), _WIDE_SCOPE_TERMS):
        return False
    return not _body_names_region(_place_text(_bounded_body(body_text)))


_PLACE_LIST_SPLIT = re.compile(r"[;|/\n]")


def _city_country(fields: str, homes: Iterable[str], *, remote_job: bool) -> str | None:
    """The country of the major cities the location fields name ("Milan" -> its country), unless one is in a home.

    Only a list entry that is the bare city name counts: "London, Ontario" or "Paris, TX" add a region the
    table cannot vouch for, so they are left alone. A remote posting is left alone too (``remote_job``, or
    "remote" in the fields): "Buenos Aires, remote" may hire across a region. A list naming a city in a home
    country ("Milan; Dublin" for a profile in that country) is not limited either.
    """
    words = set(re.findall(r"\w+", normalize_text(fields)))
    # A hybrid job is partly done in its city, even when its fields mention remote days ("Hybrid Work: combining
    # remote work with our Krakow office", campaign E15).
    if remote_job or ("remote" in words and "hybrid" not in words):
        return None
    home = {normalize_text(place) for place in homes}
    countries = _bare_city_countries(fields)
    if not countries or home.intersection(countries):
        return None
    return countries[0]


def _bare_city_countries(fields: str, *, strict: bool = False) -> list[str]:
    """The countries of the list entries that are a bare major city ("Milan; Dublin") or end in one after a
    locality ("St Leonards, Sydney"), in order. "London, Ontario" ends in a region the table cannot vouch for; an
    entry ending in a city counts each city among its pieces ("Dublin, Milan" names both countries).
    Strict confirmation requires a fully resolved list and leaves coded prefixes to the country checks.
    """
    countries: list[str] = []
    entry_words = _without_locality_mode if strict else _entry_words
    for entry in _PLACE_LIST_SPLIT.split(fields):
        if strict and any(_CODE_PREFIXED_CITY_RE.match(entry_words(part)) for part in entry.split(",")):
            continue
        if (city := _entry_city(entry_words(entry))) is not None:
            countries.append(CITY_COUNTRIES[city])
            continue
        raw_pieces = entry[:300].split(",") if "," in entry else []
        pieces = [_entry_city(entry_words(piece)) for piece in raw_pieces]
        if pieces and pieces[-1] is not None and (not strict or all(pieces)):
            countries.extend(CITY_COUNTRIES[city] for city in pieces if city is not None)
        elif pieces and pieces[0] is not None and _states_of(raw_pieces[1:], CITY_COUNTRIES[pieces[0]]):
            countries.append(CITY_COUNTRIES[pieces[0]])  # "Chennai, Tamil Nadu": the city and its own state
    return countries


def _states_of(pieces: list[str], country: str) -> bool:
    """Whether every piece names a state of ``country`` (``STATE_COUNTRIES``): "London, Ontario" names none of the
    United Kingdom's, so its city is left alone."""
    return bool(pieces) and all(STATE_COUNTRIES.get(_entry_words(piece)) == country for piece in pieces)


# A note in brackets after a place that gives a former or other name ("Chennai (ex Madras)") is not part of its name.
# Any other bracket keeps its words: "London (Ontario)" or "London (ON)" names a region the table cannot vouch for,
# and "Stockholm (HQ)" an office word. Matched on folded text; bounded and linear.
_BRACKETED_NOTE = re.compile(
    r"\([ \t]{0,3}(?:ex|formerly|former|previously|aka|also known as|antes|antiguo|antigua|ehemals|fruher"
    r"|anciennement)\b[^()]{0,100}\)"
)


def _entry_words(entry: str) -> str:
    return " ".join(re.findall(r"[\w-]+", _BRACKETED_NOTE.sub(" ", normalize_text(entry[:300]))))


# An office word after the city ("Stockholm HQ") or a country-code prefix before it ("PL-Warsaw-Lixa C",
# "DE-Berlin-Trion Building") still names only that city (campaign E15).
_OFFICE_WORDS = frozenset({"hq", "office", "offices", "campus", "headquarters", "hub"})
_CODE_PREFIXED_CITY_RE = re.compile(r"[a-z]{2}-([a-z]+)-")


def _office_place_words(entry: str) -> list[str]:
    words = entry.split()
    while words and words[-1] in _OFFICE_WORDS:
        words.pop()
    return words


def _entry_city(entry: str) -> str | None:
    words = _office_place_words(entry)
    bare = " ".join(words)
    if bare in CITY_COUNTRIES:
        return bare
    # "Taipei City" names Taipei; "Mexico City" is a key of its own, read above.
    if len(words) > 1 and words[-1] == "city" and (city := " ".join(words[:-1])) in CITY_COUNTRIES:
        return city
    coded = _CODE_PREFIXED_CITY_RE.match(entry)
    return coded.group(1) if coded and coded.group(1) in CITY_COUNTRIES else None



_LOCALITY_WORK_MODES = tuple(sorted((*rules_data.ONSITE_TERMS, "hybrid"), key=lambda mode: (-len(mode), mode)))


def _without_locality_mode(part: str) -> str:
    words = _entry_words(part)
    for mode in _LOCALITY_WORK_MODES:
        if words.endswith(f" {mode}"):
            return words.removesuffix(f" {mode}").removesuffix(" -")
        if words.startswith(f"{mode} "):
            return words.removeprefix(f"{mode} ").removeprefix("- ")
    return words


def home_locality_evidence(
    location: str, remote_text: str, home_countries: Iterable[str], *, include_city_table: bool = True,
) -> str:
    """Return a structured locality entry that places a job in a home country."""
    homes = set(home_countries)
    legacy = set(home_locality_signal_terms(homes))
    for raw_entry in _PLACE_LIST_SPLIT.split(f"{location}\n{remote_text}"):
        entry = raw_entry.strip()
        if len(entry) > 300:
            continue
        if include_city_table and homes.intersection(_bare_city_countries(entry, strict=True)):
            return entry
        if legacy:
            parts = {" ".join(_office_place_words(_without_locality_mode(part))) for part in entry.split(",")}
            if parts & legacy and parts <= legacy | homes:
                return entry
    return ""


def geo_scope(profile: Mapping[str, Any] | None) -> GeoScope:
    """``"global"`` with no preferred regions, ``"eu"`` when one is European, else ``"other"``."""
    preferred = location_scope(profile)["preferred"]
    if not preferred:
        return "global"
    return "eu" if is_european_scope(preferred) else "other"


@dataclass(frozen=True, slots=True)
class GeoAssessment:
    """Result of evaluating target-region scope, red flags, and remote policy."""
    european_scope: bool
    red_flags: bool
    remote_policy: RemotePolicy | None
    eligibility: Eligibility | None
    conflict: bool


def assess_geography(
    *,
    location: str,
    remote_text: str,
    body_text: str,
    target_regions: Iterable[str],
    eligibility_hint: str | None = None,
    home_countries: Iterable[str] = (),
    title: str = "",
) -> GeoAssessment:
    """European geography assessment (MARK III). Only European-scope callers use it.

    ``home_countries`` (``profile_home_countries``) name the home whose mention is a ``"confirmed"`` eligibility.
    A home job is remote only when its location fields or its ``title`` (``title_states_remote``) say so.
    """
    geo_text = f"{location}\n{remote_text}\n{build_geo_body_excerpt(body_text)}"
    scope = is_european_scope(target_regions)
    red_flags = (
        has_region_red_flags(geo_text)
        or bool(location and has_region_red_flags(f"Location: {location}"))
        or fields_limited_outside_europe(location, remote_text, body_text)
    )
    remote = classify_eu_remote_policy(geo_text, home_countries)
    if (remote == "remote_spain" and not reads_spain_as_home(home_countries)
            and not has_remote_work_hint(f"{location}\n{remote_text}".lower()) and not title_states_remote(title)):
        remote = None  # a job at home that no location field or title calls remote (session sl1: "Munich, Germany")
    eligibility = classify_eu_eligibility(geo_text, home_countries)
    positive = (remote is not None or eligibility is not None or eligibility_hint is not None
                or location_lists_an_eu_place(location))
    return GeoAssessment(scope, red_flags, remote, eligibility, scope and red_flags and not positive)


_EU_PLACES = (*EU_COUNTRY_TERMS, *(city for city, country in CITY_COUNTRIES.items() if country in EU_COUNTRY_TERMS),
              *SPAIN_LOCALITY_TERMS)
_LOCATION_LIST_SEPARATOR_RE = re.compile(r"[;|]|\s/\s")


def location_lists_an_eu_place(location: str) -> bool:
    """True when the location field lists several places and one of them is in the EU or is Europe itself.

    Campaign E15 (issue #156): "Milan; London; Madrid" with "Remote" was discarded as a non-EU remote role because
    London is outside the EU. Such a list goes on to review instead of a geography discard.
    """
    parts = [part for part in _LOCATION_LIST_SEPARATOR_RE.split(location or "") if part.strip()]
    return len(parts) > 1 and any(_names_eu_place(part) for part in parts)


# Region entries in a location list that hold the EU ("Europe; Canada; New York", campaign C21).
_EUROPEAN_REGION_ENTRIES = tuple(sorted({"europe", "europa", "eu", "emea", *EU_SCOPE_TERMS}))


def _names_eu_place(entry: str) -> bool:
    """An EU country or a European region in the entry, or a bare EU city: "Paris, TX" adds a region the city
    table cannot vouch for."""
    pieces = [normalize_text(piece).strip() for piece in entry.split(",") if piece.strip()]
    if any(find_terms(piece, EU_COUNTRY_TERMS) or find_terms(piece, _EUROPEAN_REGION_ENTRIES) for piece in pieces):
        return True
    return len(pieces) == 1 and bool(find_terms(pieces[0], _EU_PLACES))
