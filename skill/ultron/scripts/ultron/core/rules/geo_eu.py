"""European (EU/Spain) geography rules, applied only to European-scope profiles.

This is the only core module allowed to name European places. Everything here was
moved verbatim from ``rules/hard_filters.py``, ``rules/hard_filters_data.py`` and
``rules/geography.py``; the logic is MARK III's. Callers pick these rules only when
``geo_scope(profile) == "eu"`` (see ``rules/geography.py``).

This module is a leaf: it imports generic vocabulary from ``hard_filters_data`` and the
text helpers, and nothing imports back into it from those modules.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache

from ultron.core.models import Eligibility, RemotePolicy
from ultron.core.rules import hard_filters_signals as signals
from ultron.core.rules.city_countries import us_state_code_matches
from ultron.core.rules.hard_filters_data import (
    EXPLICIT_HIRING_SCOPE_TERMS,
    INCIDENTAL_GEO_TERMS,
    LOCATION_CONTEXT_TERMS,
    REMOTE_HINT_TERMS,
)
from ultron.core.rules.term_matching import normalize_text
from ultron.core.rules.text_patterns import (
    contains_any_substring,
    contains_any_term_boundary,
    contains_any_word_boundary,
    word_boundary_pattern,
)

# --- scope tokens (was rules/geography.py) ---------------------------------------------------

EUROPEAN_SCOPE_TOKENS = frozenset({"europe", "european", "europa", "eu", "ue", "eea", "emea", "spain", "espana"})

# --- data (was rules/hard_filters_data.py) ---------------------------------------------------

DISALLOWED_REGION_TERMS_WB_PHRASES = {
    "united states only",
    "canada only",
    "australia only",
    "uk only",
    "right to work in the uk",
    "uk right to work",
    "must be based in the uk",
    "north america only",
    "based in north america",
    "pt hours",
    "et hours",
}
# "est" removed: \best\b matched "Est. 2012" and French "est". It is now only
# treated as a US timezone when adjacent to timezone-ish context (see
# _has_est_timezone_signal).
DISALLOWED_REGION_TERMS_WB = {"pst", "cst", "mst"}

# "us only" variants with word boundaries plus an idiom guard ("join us only",
# "to us only", ...) handled in _has_us_only_signal.
US_ONLY_PATTERN = re.compile(r"\b(usa|us|u\.s\.a?\.?)[\s\-]?only\b", re.IGNORECASE)
US_ONLY_IDIOM_PRECEDERS = {
    "join", "to", "for", "with", "contact", "email", "reach", "call", "message", "tell",
}

SECURITY_CLEARANCE_PATTERN = re.compile(r"\bsecurity clearance\b", re.IGNORECASE)
SECURITY_CLEARANCE_NEGATIONS = ("no ", "without ", "not require")

# "est" only counts as a US timezone signal when adjacent to timezone context
# ("5pm EST", "EST hours", "(EST)", "EST time zone", ...).
EST_TZ_CONTEXT_PATTERN = re.compile(
    r"\(\s*est\s*\)"
    r"|\best\b[^a-z0-9]{0,4}(?:time\s*zone|timezone|time|hours|business)"
    r"|(?:\b(?:time[ \t]{0,2}zone|hours|utc[+\-]?\d{0,2})\b|\btime[ \t]{0,2}:"
    r"|\b\d{1,2}(?::\d{2})?[ \t]{0,2}(?:am|pm)\b)[^a-z0-9]{0,4}\best\b",
    re.IGNORECASE,
)
NON_EU_LOCATION_TERMS = {
    "uk",
    "united kingdom",
    "england",
    "scotland",
    "wales",
    "london",
    "cardiff",
    "canada",
    "toronto",
    "vancouver",
    "montreal",
    "mexico",
    "mexico city",
    "japan",
    "tokyo",
    "uae",
    "united arab emirates",
    "dubai",
    "australia",
    "sydney",
    "melbourne",
    "new zealand",
    "auckland",
    "singapore",
    "china",
    "bangladesh",
    "dhaka",
    "brazil",
    "india",
    "bangalore",
    "bengaluru",
    "mumbai",
    "delhi",
    "hyderabad",
    "pakistan",
    "islamabad",
    "karachi",
    "lahore",
    "philippines",
    "manila",
    # Spanish names of the countries above (accent-folded: the text is normalized before matching).
    "brasil",
    "japon",
    "reino unido",
}
# Countries outside Europe that postings restrict remote work to ("Fully remote from Argentina only"), with
# their Spanish names. Unlike NON_EU_LOCATION_TERMS they only flag a posting that names no European scope
# at all ("Remote within the EU; founders from Israel" stays eligible).
NON_EU_SCOPED_COUNTRY_TERMS = {
    "argentina",
    "chile",
    "colombia",
    "peru",
    "uruguay",
    "vietnam",
    "south korea",
    "corea del sur",
    "israel",
    "turkey",
    "turkiye",
    "turquia",
    "saudi arabia",
    "arabia saudi",
    "arabia saudita",
    "indonesia",
    "malaysia",
    "malasia",
    "thailand",
    "tailandia",
    "nigeria",
    "kenya",
    "south africa",
    "sudafrica",
    "egypt",
    "egipto",
}
# "worldwide" keeps a posting open to anyone: "Remote worldwide, including Argentina" is not restricted.
NON_EU_SCOPED_COUNTRY_OVERRIDE_TERMS = {"emea", "europe", "europa", "eu", "ue", "eea", "worldwide"}
# Multi-country regions outside Europe, flagged only when no region that includes Europe is named:
# "Remote (EMEA or APAC)" and "Remote worldwide, APAC preferred" stay eligible.
NON_EU_REGION_TERMS = {
    "latam",
    "latin america",
    "america latina",
    "latinoamerica",
    "apac",
    "asia pacific",
    "asia-pacific",
}
NON_EU_REGION_OVERRIDE_TERMS = NON_EU_SCOPED_COUNTRY_OVERRIDE_TERMS | {"worldwide"}

EU_COUNTRY_TERMS = {
    "austria",
    "belgium",
    "bulgaria",
    "croatia",
    "cyprus",
    "czech republic",
    "czechia",
    "denmark",
    "estonia",
    "finland",
    "france",
    "germany",
    "greece",
    "hungary",
    "ireland",
    "italy",
    "latvia",
    "lithuania",
    "luxembourg",
    "malta",
    "netherlands",
    "poland",
    "portugal",
    "romania",
    "slovakia",
    "slovenia",
    "spain",
    "espana",
    "sweden",
}
EU_SCOPE_TERMS = {"eea", "european economic area", "schengen", "european union"}
# EEA members outside the EU: a profile targeting them is European too. In a posting they never count as EU
# locations, but they do give European eligibility ("remote from anywhere in Norway"). "Norge" is Norway's
# own name; Iceland's ("Island") is left out because it is an ordinary English word.
EEA_NON_EU_COUNTRY_TERMS = {"iceland", "liechtenstein", "norway", "norge"}

# English place adjectives for an explicit closed list of residents. Keep this vocabulary
# separate from country names in ordinary prose, where the words can describe a language.
RESIDENCE_COUNTRIES = {
    "albanian": "albania", "algerian": "algeria", "american": "united states", "argentine": "argentina",
    "argentinian": "argentina", "armenian": "armenia", "australian": "australia", "austrian": "austria",
    "azerbaijani": "azerbaijan", "bahraini": "bahrain", "belarusian": "belarus", "belgian": "belgium",
    "bosnian": "bosnia and herzegovina", "brazilian": "brazil", "british": "united kingdom", "bulgarian": "bulgaria",
    "canadian": "canada", "chilean": "chile", "chinese": "china", "colombian": "colombia", "costa rican": "costa rica",
    "croatian": "croatia", "cypriot": "cyprus", "czech": "czech republic", "danish": "denmark",
    "dutch": "netherlands", "ecuadorian": "ecuador", "egyptian": "egypt",
    "emirati": "united arab emirates", "estonian": "estonia", "filipino": "philippines", "finnish": "finland",
    "french": "france", "german": "germany", "greek": "greece", "guatemalan": "guatemala", "honduran": "honduras",
    "hungarian": "hungary", "icelandic": "iceland", "indian": "india", "indonesian": "indonesia", "irish": "ireland",
    "israeli": "israel", "italian": "italy", "japanese": "japan", "kazakhstani": "kazakhstan", "kenyan": "kenya",
    "kuwaiti": "kuwait", "latvian": "latvia", "lithuanian": "lithuania", "luxembourgish": "luxembourg",
    "malaysian": "malaysia", "maltese": "malta", "mexican": "mexico", "moldovan": "moldova", "moroccan": "morocco",
    "nicaraguan": "nicaragua", "nigerian": "nigeria", "north macedonian": "north macedonia", "norwegian": "norway",
    "omani": "oman", "pakistani": "pakistan", "paraguayan": "paraguay", "peruvian": "peru", "polish": "poland",
    "portuguese": "portugal", "qatari": "qatar", "romanian": "romania", "russian": "russia",
    "salvadoran": "el salvador", "saudi": "saudi arabia", "saudi arabian": "saudi arabia", "serbian": "serbia",
    "singaporean": "singapore", "slovak": "slovakia", "slovenian": "slovenia", "south african": "south africa",
    "south korean": "south korea", "spanish": "spain", "swedish": "sweden", "swiss": "switzerland",
    "taiwanese": "taiwan", "thai": "thailand", "tunisian": "tunisia", "turkish": "turkey", "ukrainian": "ukraine",
    "uruguayan": "uruguay", "venezuelan": "venezuela", "vietnamese": "vietnam",
}

EU_TIMEZONE_TERMS = {"cet", "cest", "gmt+1", "gmt+2", "utc+1", "utc+2"}
EU_DIRECT_REMOTE_TERMS = {
    "remote eu",
    "remote - eu",
    "eu - remote",
    "within eu",
    "remote europe",
    "remote - europe",
    "europe - remote",
    "within europe",
    "remoto europa",
    "remoto en europa",
    "toda europa",
    "en toda europa",
    "remoto ue",
    "desde europa",
    "desde espana",
}
EMEA_DIRECT_TERMS = {
    "remote emea",
    "remote - emea",
    "emea - remote",
    "within emea",
    "across emea",
    "emea candidates",
    "candidates in emea",
    "emea residents",
    "based in emea",
    "hiring in emea",
    "location: emea",
    # Location fields of home-based roles ("Home based - EMEA", Canonical's Greenhouse board).
    "home based - emea",
    "home-based - emea",
}
US_STATE_TERMS_WB = {
    "california",
    "new york",
    "texas",
    "washington",
    "colorado",
    "massachusetts",
    "illinois",
    "georgia",
    "virginia",
    "florida",
    "north carolina",
    "oregon",
    "pennsylvania",
    "maryland",
    "ohio",
    "arizona",
    "michigan",
    "minnesota",
    "utah",
    "connecticut",
}
US_CITY_TERMS = {
    "san francisco",
    "new york city",
    "nyc",
    "seattle",
    "austin",
    "boston",
    "chicago",
    "los angeles",
    "denver",
    "atlanta",
    "washington dc",
    "washington, dc",
    "washington d.c.",
    "washington, d.c.",
    "silicon valley",
    "mountain view",
    "palo alto",
    "sunnyvale",
    "menlo park",
    "san jose",
    "san mateo",
    "cupertino",
    "redmond",
}
US_EXPLICIT_TERMS = {
    "united states",
    "united states of america",
    "usa remote",
    "us remote",
    "u.s. (remote)",
    "u.s. remote",
    "location: u.s.",
    "location: u.s.a",
    "location: usa",
    "us-based",
    "us based",
    "u.s. based",
    "u.s.-based",
    "location: united states",
    "estados unidos",
    "ee.uu.",
    "ee.uu",
    "ee. uu.",
    "eeuu",
}
US_REMOTE_LOCATION_PATTERNS = (
    r"\bremote\s*[-–]?\s*\(?\s*u\.?\s*s\.?\s*a?\s*\)?\b",
    r"\blocation\s*:\s*united states\b",
    r"\bunited states of america\b",
)

# A security-clearance requirement only reads as a US regional exclusion with one of these
# cues. The bare pronoun "us" ("work with us") is deliberately absent.
US_CLEARANCE_REGION_TERMS = {
    "usa",
    "u.s.",
    "united states",
    "federal",
    "dod",
    "us citizen",
    "us citizens",
    "us person",
    "us persons",
    "us national",
    "us nationals",
}

SPAIN_NEGATION_TERMS = (
    "cannot hire",
    "not able to hire",
    "unable to hire",
    "except",
    "excluding",
    "outside",
)

# Inline literals of MARK III's ``classify_remote_policy`` (same order, same values).
REMOTE_EUROPE_PHRASES = (
    "remote europe",
    "within europe",
    "remoto europa",
    "remoto en europa",
    "toda europa",
    "en toda europa",
    "desde europa",
)
REMOTE_EU_PHRASES = ("remote eu", "within eu", "remoto ue")
HYPHENATED_REMOTE_EUROPE_PHRASES = ("remote - europe", "europe - remote", "home based - europe", "home-based - europe")
HYPHENATED_REMOTE_EU_PHRASES = ("remote - eu", "eu - remote")
SPAIN_TERMS = ("spain", "espana")
SPAIN_LOCALITY_TERMS = (
    "galicia",
    "a coruna",
    "coruna",
    "vigo",
    "santiago de compostela",
    "pontevedra",
    "lugo",
    "ourense",
    "madrid",
    "barcelona",
    "valencia",
    "sevilla",
    "seville",
    "bilbao",
    "malaga",
    "zaragoza",
    "pamplona",
    "san sebastian",
    "donostia",
    "valladolid",
    "oviedo",
    "gijon",
    "alicante",
    "murcia",
)

# Literals that other modules used inline (discovery ranking and ATS extraction).
# Behaviour is unchanged; they only live here so no other core file names European places.
EUROPEAN_RANK_HINTS = ("eu", "europe", "spain")
EXTRACTOR_LOCATION_MARKERS = ("spain", "europe", "eu", "emea")
EXTRACTOR_COMPENSATION_OVERRIDE_TERMS = ("eu", "europe", "emea", "spain", "espana")

# --- rules (was rules/hard_filters.py) -------------------------------------------------------


# Localities above that share their name with a Latin American city ("Valencia", Venezuela): never read as Spain's.
_SHARED_LOCALITY_NAMES = frozenset({"valencia"})


def locality_country(place: str) -> str | None:
    """Spain's name when ``place`` (normalized) is one of its localities with no namesake abroad, else ``None``."""
    if place in SPAIN_LOCALITY_TERMS and place not in _SHARED_LOCALITY_NAMES:
        return SPAIN_TERMS[0]
    return None


def home_locality_terms(home_places: Iterable[str]) -> tuple[str, ...]:
    """Places that belong to a profile's home country: Spain's localities for a Spain-based profile."""
    if any(place in SPAIN_TERMS for place in home_places):
        return (*SPAIN_TERMS, *SPAIN_LOCALITY_TERMS)
    return ()


@lru_cache(maxsize=128)
def _fold_accents(text: str) -> str:
    """Strip combining marks so accented geo terms match ASCII vocabulary.

    E.g. "España" folds to "Espana" and can match the term "espana".
    """
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def home_signal_terms(home_countries: Iterable[str] = ()) -> tuple[str, ...]:
    """The country names whose positive mention marks a job open to the profile's home country.

    They are the profile's home country spellings (``home_countries``). A profile in Spain, or one with no home
    country (only regions such as "Remote EU"), keeps Spain's, the home these rules were written for.
    """
    names = tuple(dict.fromkeys(_fold_accents(name).lower().strip() for name in home_countries if name.strip()))
    if not names or any(name in SPAIN_TERMS for name in names):
        return SPAIN_TERMS
    return names


def reads_spain_as_home(home_countries: Iterable[str] = ()) -> bool:
    """Whether ``home_signal_terms`` reads Spain as the home: a profile in Spain or with no home country."""
    return home_signal_terms(home_countries) == SPAIN_TERMS


def home_locality_signal_terms(home_countries: Iterable[str] = ()) -> tuple[str, ...]:
    """The localities that confirm an on-site job is at home: Spain's when ``home_signal_terms`` reads Spain, else none."""
    return SPAIN_LOCALITY_TERMS if reads_spain_as_home(home_countries) else ()


def _has_positive_home_signal(text: str, terms: tuple[str, ...] = SPAIN_TERMS) -> bool:
    """True when the home country (Spain unless ``terms`` names another, see ``home_signal_terms``) is mentioned as a
    positive hiring signal.

    Accent-folds the text so "España" matches, and ignores mentions preceded
    by negation ("cannot hire in Spain", "excluding Spain", ...).
    """
    folded = _fold_accents(text).lower()
    for term in terms:
        for match in word_boundary_pattern(term).finditer(folded):
            prefix = folded[max(0, match.start() - 30) : match.start()]
            if any(neg in prefix for neg in SPAIN_NEGATION_TERMS):
                continue
            return True
    return False


def _has_us_only_signal(text: str) -> bool:
    """Word-boundary "us only"/"usa only"/"u.s. only" with an idiom guard.

    Skips pronoun idioms like "join us only", "to us only", "for us only".
    """
    low = text.lower()
    for match in US_ONLY_PATTERN.finditer(low):
        prefix_words = low[max(0, match.start() - 12) : match.start()].split()
        if match.group(1) == "us" and prefix_words and prefix_words[-1] in US_ONLY_IDIOM_PRECEDERS:
            continue
        return True
    return False


def _has_security_clearance_requirement(text: str) -> bool:
    """True for "security clearance" unless locally negated.

    "No security clearance required" / "does not require a security
    clearance" / "security clearance not required" must not fire.
    """
    low = text.lower()
    for match in SECURITY_CLEARANCE_PATTERN.finditer(low):
        prefix = low[max(0, match.start() - 30) : match.start()]
        suffix = low[match.end() : match.end() + 30]
        if any(neg in prefix for neg in SECURITY_CLEARANCE_NEGATIONS):
            continue
        if "not require" in suffix:
            continue
        return True
    return False


def _has_est_timezone_signal(text: str) -> bool:
    """True only when "est" appears with timezone context, not "Est. 2012"."""
    return EST_TZ_CONTEXT_PATTERN.search(text) is not None


def _has_disallowed_region_terms(text: str) -> bool:
    low = text.lower()
    if contains_any_word_boundary(low, DISALLOWED_REGION_TERMS_WB_PHRASES):
        return True
    if _has_us_only_signal(low):
        return True
    if not _has_security_clearance_requirement(low):
        return False
    # Clearance is not inherently US-specific. Require geographic/federal
    # context before treating it as a regional exclusion signal.
    return contains_any_word_boundary(low, US_CLEARANCE_REGION_TERMS)


def _iter_term_windows(text: str, term: str, *, radius: int = 80, word_boundary: bool = False) -> Iterable[str]:
    pattern = word_boundary_pattern(term) if word_boundary else re.compile(re.escape(term), re.IGNORECASE)
    for match in pattern.finditer(text):
        start = max(0, match.start() - radius)
        end = min(len(text), match.end() + radius)
        yield text[start:end]


def _has_pattern_match(text: str, patterns: Iterable[str]) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


def _window_has_us_disqualifier(window: str) -> bool:
    if contains_any_term_boundary(window, US_EXPLICIT_TERMS):
        return True
    if contains_any_substring(window, US_CITY_TERMS):
        return True
    if contains_any_word_boundary(window, US_STATE_TERMS_WB):
        return True
    return _has_pattern_match(window, US_REMOTE_LOCATION_PATTERNS)


def _has_eu_country_in_location_context(text: str) -> bool:
    return _has_term_in_location_context(text, EU_COUNTRY_TERMS, radius=80, word_boundary=True)


def _has_eea_country_in_location_context(text: str) -> bool:
    return _has_term_in_location_context(text, EEA_NON_EU_COUNTRY_TERMS, radius=80, word_boundary=True)


def _has_non_eu_location_in_context(text: str) -> bool:
    return _has_term_in_location_context(
        text,
        NON_EU_LOCATION_TERMS,
        radius=80,
        word_boundary=True,
        reject_if_us_disqualifier=False,
    )


def _has_scoped_non_eu_place_in_context(text: str) -> bool:
    """Non-EU countries/regions that only count when the text names no European (or worldwide) scope."""
    for terms, overrides in (
        (NON_EU_SCOPED_COUNTRY_TERMS, NON_EU_SCOPED_COUNTRY_OVERRIDE_TERMS),
        (NON_EU_REGION_TERMS, NON_EU_REGION_OVERRIDE_TERMS),
    ):
        if contains_any_word_boundary(text, overrides):
            continue
        if _has_term_in_location_context(text, terms, radius=80, word_boundary=True, reject_if_us_disqualifier=False):
            return True
    return False


def _has_term_in_location_context(
    text: str,
    terms: Iterable[str],
    *,
    radius: int = 80,
    word_boundary: bool = False,
    require_location_context: bool = True,
    reject_if_us_disqualifier: bool = True,
) -> bool:
    for term in terms:
        for window in _iter_term_windows(text, term, radius=radius, word_boundary=word_boundary):
            if require_location_context and not contains_any_substring(window, LOCATION_CONTEXT_TERMS):
                continue
            if reject_if_us_disqualifier and _window_has_us_disqualifier(window):
                continue
            if contains_any_substring(window, EXPLICIT_HIRING_SCOPE_TERMS):
                return True
            cleaned_window = re.sub(r"\bhome\s+offices?\s+in\b", "home_workplace", window, flags=re.IGNORECASE)
            if contains_any_substring(cleaned_window, INCIDENTAL_GEO_TERMS):
                continue
            return True
    return False


def _has_us_state_in_location_context(text: str) -> bool:
    for state in US_STATE_TERMS_WB:
        for window in _iter_term_windows(text, state, radius=80, word_boundary=True):
            if not contains_any_substring(window, LOCATION_CONTEXT_TERMS):
                continue
            # Avoid false positives like Georgia country when explicit EU context is present.
            if contains_any_word_boundary(window, EU_SCOPE_TERMS):
                continue
            if contains_any_word_boundary(window, {"europe", "eu", "eea", "schengen"}) or contains_any_substring(
                window, EU_COUNTRY_TERMS
            ):
                continue
            cleaned_window = re.sub(r"\bhome\s+offices?\s+in\b", "home_workplace", window, flags=re.IGNORECASE)
            if contains_any_substring(cleaned_window, INCIDENTAL_GEO_TERMS) and not contains_any_substring(
                window, EXPLICIT_HIRING_SCOPE_TERMS
            ):
                continue
            if state == "georgia" and not signals.georgia_window_is_us_state(window):
                continue
            return True
    return False


def _has_eu_eligibility_signal(text: str) -> bool:
    if _has_positive_home_signal(text):
        return True
    if contains_any_substring(text, EU_DIRECT_REMOTE_TERMS):
        return True
    if _has_term_in_location_context(text, EU_SCOPE_TERMS, word_boundary=True):
        return True
    if _has_eu_country_in_location_context(text) or _has_eea_country_in_location_context(text):
        return True
    if contains_any_substring(text, EMEA_DIRECT_TERMS):
        return True
    return bool(contains_any_word_boundary(text, EU_TIMEZONE_TERMS) and contains_any_substring(text, REMOTE_HINT_TERMS))


def _has_us_city_in_context(text: str) -> bool:
    for city in US_CITY_TERMS:
        for window in _iter_term_windows(text, city, radius=80, word_boundary=False):
            if contains_any_substring(window, EXPLICIT_HIRING_SCOPE_TERMS):
                return True
            cleaned_window = re.sub(r"\bhome\s+offices?\s+in\b", "home_workplace", window, flags=re.IGNORECASE)
            if contains_any_substring(cleaned_window, INCIDENTAL_GEO_TERMS) and not re.search(
                r"\b(?:location\s*:|based in|hiring in|candidates in)\b", cleaned_window, re.IGNORECASE
            ):
                continue
            return True
    return False


# A US state code with no ZIP code that may also name one of these countries ("Milano, MI") is no US evidence.
_EUROPEAN_COUNTRY_NAMES = frozenset(EU_COUNTRY_TERMS | EEA_NON_EU_COUNTRY_TERMS)


def _has_us_state_code_signal(raw_text: str, home_countries: Iterable[str] = ()) -> bool:
    for match in us_state_code_matches(raw_text, home_countries, plausible=_EUROPEAN_COUNTRY_NAMES):
        window = (raw_text or "")[max(0, match.start() - 60) : min(len(raw_text or ""), match.end() + 40)]
        low_w = window.lower()
        if any(term in low_w for term in INCIDENTAL_GEO_TERMS) or contains_any_substring(low_w, EU_COUNTRY_TERMS):
            continue
        return True
    return False


def _has_us_location_signal(text: str, *, raw_text: str = "", home_countries: Iterable[str] = ()) -> bool:
    if contains_any_term_boundary(text, US_EXPLICIT_TERMS):
        return True
    if _has_us_city_in_context(text):
        return True
    if _has_pattern_match(text, US_REMOTE_LOCATION_PATTERNS):
        return True
    if raw_text and _has_us_state_code_signal(raw_text, home_countries):
        return True
    return _has_us_state_in_location_context(text)


def has_region_red_flags(
    text: str, home_countries: Iterable[str] = (), *, state_code_text: str | None = None,
) -> bool:
    """Return True if text indicates non-EU/US-only location eligibility barriers.

    ``home_countries`` keep a US state code that may name a home region ("Milano, MI 20121" for Italy) from counting.
    ``state_code_text`` limits abbreviation matching to structured locations and explicit eligibility statements.
    """
    raw = (text or "") if state_code_text is None else state_code_text
    low = normalize_text(text)
    has_strong_us = _has_disallowed_region_terms(low)
    has_tz_us = contains_any_word_boundary(low, DISALLOWED_REGION_TERMS_WB) or _has_est_timezone_signal(low)
    has_loc_us = _has_us_location_signal(low, raw_text=raw, home_countries=home_countries)
    has_loc_non_eu = _has_non_eu_location_in_context(low) or _has_scoped_non_eu_place_in_context(low)
    has_eu_signal = _has_eu_eligibility_signal(low)

    if has_strong_us and not has_eu_signal:
        return True
    if has_loc_non_eu and not has_eu_signal:
        return True
    return bool((has_tz_us or has_loc_us) and not has_eu_signal)


def classify_eu_remote_policy(text: str, home_countries: Iterable[str] = ()) -> RemotePolicy | None:
    """Classify explicit European remote geography without inventing missing evidence.

    ``"remote_spain"`` is the code of a job open to the profile's home country (``home_signal_terms``).
    ``None`` means that the text did not provide a reliable policy signal.
    """
    low = normalize_text(text)
    if _has_positive_home_signal(low, home_signal_terms(home_countries)):
        return "remote_spain"
    if any(token in low for token in REMOTE_EUROPE_PHRASES):
        return "remote_europe"
    if any(token in low for token in REMOTE_EU_PHRASES):
        return "remote_eu"
    if _has_term_in_location_context(low, EU_SCOPE_TERMS, word_boundary=True):
        return "remote_eu"
    if _has_eu_country_in_location_context(low):
        return "remote_eu"
    if _has_eea_country_in_location_context(low):
        return "remote_europe"  # in Europe, not in the EU
    if contains_any_substring(low, EMEA_DIRECT_TERMS):
        return "remote_emea"
    if contains_any_word_boundary(low, EU_TIMEZONE_TERMS) and contains_any_substring(low, REMOTE_HINT_TERMS):
        return "remote_europe"
    if any(token in low for token in HYPHENATED_REMOTE_EUROPE_PHRASES):
        return "remote_europe"
    if any(token in low for token in HYPHENATED_REMOTE_EU_PHRASES):
        return "remote_eu"
    return None


def classify_eu_eligibility(text: str, home_countries: Iterable[str] = ()) -> Eligibility | None:
    """Classify EU eligibility from normalized textual evidence: ``"confirmed"`` names the home country.

    The result is a confidence label used by the evaluator, not an automatic
    acceptance decision.
    """
    low = normalize_text(text)
    if _has_positive_home_signal(low, home_signal_terms(home_countries)):
        return "confirmed"
    if contains_any_substring(low, EU_DIRECT_REMOTE_TERMS):
        return "high"
    if _has_term_in_location_context(low, EU_SCOPE_TERMS, word_boundary=True):
        return "high"
    if _has_eu_country_in_location_context(low) or _has_eea_country_in_location_context(low):
        return "high"
    if contains_any_substring(low, EMEA_DIRECT_TERMS) and (
        contains_any_word_boundary(low, {"cet", "cest"}) or "european hours" in low or "eu entity" in low
    ):
        return "medium"
    if contains_any_word_boundary(low, EU_TIMEZONE_TERMS) and contains_any_substring(low, REMOTE_HINT_TERMS):
        return "medium"
    return None
