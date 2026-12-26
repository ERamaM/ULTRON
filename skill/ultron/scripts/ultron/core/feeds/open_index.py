"""The public index of open postings on employer job boards (Stapply job postings, CC0 1.0).

A daily Parquet snapshot of the postings on about 200,000 employer boards: https://data.stapply.ai. It names employers
that neither the seed inventory nor web search reaches, from the first search on. This module turns a profile into
the two bounded queries that read it and the answers into feed rows. Nothing about the profile leaves the computer:
the filter runs locally on the columns that are read.

Only applicant tracking systems and employers' own sites are used (``EMPLOYER_SOURCES``). Job boards and public
employment services in the snapshot are left out, and so is any posting on a host the owner blocks
(``is_blocked_source``), whatever its source is called.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.demand import RoleFamilyTitles, family_titles
from ultron.core.discovery.localization_data import ISO_COUNTRIES
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.geography import is_european_scope, location_scope, profile_home_countries
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.core.text_clean import clean_text

SOURCE_ID = "open_index"
SNAPSHOT_URL = "https://storage.stapply.ai/jobs/v1/all.parquet"
SNAPSHOT_HOST = "storage.stapply.ai"

EMPLOYER_SOURCES = (
    "adp", "applicantpro", "applicantstack", "applitrack", "ashby", "avature", "bamboohr", "bite", "bizneo", "brassring",
    "breezy", "career_site", "careerplug", "catsone", "clearcompany", "cornerstone", "coveto", "darwinbox", "dayforce",
    "dvinci", "eightfold", "gem", "gr8people", "greenhouse", "gupy", "gusto", "hireology", "hiringthing", "homerun",
    "icims", "isolved_hire", "jazzhr", "jibe", "jobtoolz", "jobvite", "keka", "lever", "onapply", "onlyfy",
    "oracle", "pageup", "paradox", "paylocity", "peopleadmin", "personio", "phenom", "pinpoint", "reachmee",
    "recruitee", "recruiterbox", "recruiterflow", "rippling", "softgarden", "successfactors", "taleo",
    "taleo_enterprise", "talentbrew", "talentsoft", "teamtailor", "ukg", "varbi", "workable", "workday", "zoho_recruit",
)

# Countries of the regions an open remote scope names ("Remote LATAM"): neither region is one continent of the index.
# Europe, which is one, comes from ``is_european_scope``.
_LATAM = ("AR", "BO", "BR", "CL", "CO", "CR", "CU", "DO", "EC", "GT", "HN", "MX", "NI", "PA", "PE", "PY", "SV", "UY", "VE")
_APAC = ("AU", "BD", "CN", "HK", "ID", "IN", "JP", "KH", "KR", "LK", "MY", "NP", "NZ", "PH", "PK", "SG", "TH", "TW", "VN")
_REGION_COUNTRIES = {"latam": _LATAM, "latin america": _LATAM, "latinoamerica": _LATAM, "apac": _APAC,
                     "asia pacific": _APAC, "asia": _APAC}

TITLE_COLUMNS = ("title",)
POSTING_COLUMNS = ("title", "company", "location", "url", "is_remote", "workplace_type", "posted_at",
                   "application_deadline", "ats_type")
TEXT_COLUMNS = ("url", "description")
# Their posting pages are built by scripts, so the text comes from the index instead of the page.
TEXT_SOURCES = frozenset({"adp", "cornerstone", "dayforce", "oracle", "ukg"})

MAX_TERMS = 60
MAX_TITLES = 3_000
MAX_POSTINGS = 400
MAX_PER_COMPANY = 8
# Judging from the index opens no page: it ranks many more postings by fit, and a large employer may take more places.
MAX_POSTINGS_BROAD = 2_000
MAX_PER_COMPANY_BROAD = 20
# With this many postings in the profile's cities, on-site postings elsewhere in the country are left out.
ENOUGH_IN_CITIES = 40
REMOTE_PLACE = "remote|home.?based|anywhere|worldwide"
REGION_PLACE = "europe|emea|latam|latin america|apac|global"
EUROPE_PLACE = "(^|[^a-z])(eu|eea|emea|europe)([^a-z]|$)"
_WORD = re.compile(r"[a-z0-9+#]+")
_FILLER = frozenset({"and", "the", "for", "of", "in", "de", "del", "la", "el", "los", "las", "y", "e", "und", "der",
                     "die", "et", "du", "des", "le", "senior", "sr", "mid", "level", "ii"})
# A shorter word is only matched whole: "ai" is not part of "retail".
_WHOLE_WORD_CHARS = 4


@dataclass(frozen=True)
class IndexQuery:
    """The fixed SQL condition of the first pass and the values bound to it."""

    where: str
    params: tuple[Any, ...]


def _term_words(term: object) -> tuple[str, ...]:
    words = _WORD.findall(normalize_text(str(term or "")))
    return tuple(dict.fromkeys(w for w in words if len(w) > 1 and w not in _FILLER))


def title_terms(profile: Mapping[str, Any]) -> list[tuple[str, ...]]:
    """The word groups that select a title: every word of at least one group must appear in it."""
    criteria = profile.get("criteria") or {}
    templates = profile.get("query_templates") or {}
    named = (*(criteria.get("target_titles") or ()), *(templates.get("localized_titles") or ()),
             *(criteria.get("role_focus_terms") or ()), *(templates.get("core_titles") or ()),
             *(templates.get("titles") or ()), *RoleFamilyTitles.from_profile(profile).role_terms)
    signals = (term for term in criteria.get("role_signal_terms") or () if len(_term_words(term)) > 1)
    groups = dict.fromkeys(group for term in (*named, *signals) if (group := _term_words(term)))
    return list(groups)[:MAX_TERMS]


def title_condition(groups: Iterable[tuple[str, ...]]) -> tuple[str, list[str]]:
    """The SQL condition that a title holds every word of a group, and the words to bind."""
    title = "strip_accents(lower(title))"
    clauses, params = [], []
    for group in groups:
        parts = []
        for word in group:
            if len(word) < _WHOLE_WORD_CHARS:
                parts.append(f"regexp_matches({title}, ?)")
                params.append(rf"(^|[^a-z0-9]){re.escape(word)}([^a-z0-9]|$)")
            else:
                parts.append(f"contains({title}, ?)")
                params.append(word)
        clauses.append(f"({' AND '.join(parts)})")
    return " OR ".join(clauses), params


def open_countries(places: Iterable[str]) -> list[str]:
    """Countries of the wide regions outside Europe that the profile's places name."""
    named = (codes for place in places for key, codes in _REGION_COUNTRIES.items() if key in place)
    return list(dict.fromkeys(code for codes in named for code in codes))


def open_to_europe(places: Iterable[str]) -> bool:
    """Whether the profile's normalized places accept remote work from anywhere in Europe."""
    remote = [place for place in places if "remote" in place or place in {"europe", "eu", "emea"}]
    return any(re.search(r"\b(?:eu|europe|emea|eea)\b", place) for place in remote) and is_european_scope(remote)


def index_query(profile: Mapping[str, Any]) -> IndexQuery | None:
    """The first pass for ``profile``, or ``None`` when it names no role or no country the snapshot can filter by."""
    criteria = profile.get("criteria") or {}
    groups = title_terms(profile)
    homes = list(dict.fromkeys(ISO_COUNTRIES[c] for c in profile_home_countries(criteria) if c in ISO_COUNTRIES))
    scope = [normalize_text(place) for place in location_scope(profile)["preferred"]]
    countries, europe = open_countries(scope), open_to_europe(scope)
    if not groups or not (homes or countries or europe):
        return None
    may_be_remote = "is_remote IS NOT FALSE AND coalesce(workplace_type, '') NOT IN ('onsite', 'hybrid')"
    # Some boards (Greenhouse) leave the remote fields empty and say it only in the location: "Remote - Europe".
    says_remote = ("(is_remote OR workplace_type = 'remote' OR (is_remote IS NULL AND workplace_type IS NULL "
                   f"AND (regexp_matches(lower(location), '{REMOTE_PLACE}') "
                   # A region alone is a remote job; "Milano, Europe, Italy" is an office.
                   f"OR (country_iso IS NULL AND regexp_matches(lower(location), '{REGION_PLACE}')))))")
    places, params = [], [list(EMPLOYER_SOURCES)]
    if homes:
        at_home = "list_contains(?, country_iso)"
        places.append(f"({at_home} AND {may_be_remote})" if is_remote_required(criteria) else at_home)
        params.append(homes)
    if countries or europe:
        in_region = ["country_iso IS NULL"]
        if countries:
            in_region.append("list_contains(?, country_iso)")
            params.append(countries)
        if europe:
            in_region.append(f"region = 'Europe' OR regexp_matches(lower(location), '{EUROPE_PLACE}')")
        places.append(f"({says_remote} AND ({' OR '.join(in_region)}))")
    titles, words = title_condition(groups)
    where = (f"list_contains(?, ats_type) AND is_stale IS NOT TRUE AND ({' OR '.join(places)}) AND ({titles})")
    return IndexQuery(where, (*params, *words))


def _sampled(rows: list[int], limit: int) -> list[int]:
    return rows if len(rows) <= limit else [rows[i * len(rows) // limit] for i in range(limit)]


def excluded_title_terms(profile: Mapping[str, Any]) -> tuple[str, ...]:
    """The levels and roles the profile rules out: such titles would only use up the places of postings that fit."""
    criteria = profile.get("criteria") or {}
    return (*((criteria.get("seniority") or {}).get("excluded_terms") or ()), *(criteria.get("exclusion_terms") or ()),
            *((profile.get("query_templates") or {}).get("exclusion_terms") or ()))


def family_rows(profile: Mapping[str, Any], titles: list[dict[str, Any]], *, broad: bool = False) -> list[int]:
    """File positions of the titles in the profile's role family, spread evenly over the file when there are too many.

    ``broad`` adds, in the places left, the other titles the query found: they name the profile's words and none of its
    exclusions, and the agent can tell the role from the text.
    """
    matches = family_titles(profile)
    excluded = excluded_title_terms(profile)
    verdicts: dict[str, bool | None] = {}
    kept, others = [], []
    for item in titles:
        title = str(item["title"] or "")
        if title not in verdicts:
            verdicts[title] = None if find_terms(title, excluded) else matches(title)
        if verdicts[title]:
            kept.append(int(item["row"]))
        elif verdicts[title] is False:
            others.append(int(item["row"]))
    kept = _sampled(kept, MAX_TITLES)
    return kept + _sampled(others, MAX_TITLES - len(kept)) if broad and len(kept) < MAX_TITLES else kept


def outside_home_cities(row: Mapping[str, Any], cities: tuple[str, ...]) -> bool:
    """Whether a feed row is an on-site posting outside ``cities`` (``home_cities``)."""
    place = normalize_text(row["location"])
    return bool(cities) and not any(city in place for city in cities) and not _open_place(row)


def home_cities(profile: Mapping[str, Any]) -> tuple[str, ...]:
    """The profile's own places below country level, which come first among its country's postings."""
    scope = location_scope(profile)
    names = (normalize_text(place) for place in (*scope["preferred"], *scope["eligibility_terms"]))
    return tuple(dict.fromkeys(n for n in names if len(n) > 3 and n not in ISO_COUNTRIES and "remote" not in n))


def _open_place(row: Mapping[str, Any]) -> bool:
    """Whether a posting outside the profile's cities may still be worked from them: remote, or no city given."""
    return row["remote_hint"] == "remote" or normalize_text(row["location"]).strip(" .,") in {"", *ISO_COUNTRIES}


def index_rows(profile: Mapping[str, Any], postings: Iterable[dict[str, Any]], *,
               per_company: int = MAX_PER_COMPANY, limit: int = MAX_POSTINGS,
               whole_country: bool = False) -> list[dict[str, Any]]:
    """Feed rows of the best ``limit``: the profile's cities first, then its role family, then the newest, a few
    per employer.

    ``whole_country`` keeps on-site postings outside the cities even when the cities supply enough.
    """
    matches = family_titles(profile)
    cities = home_cities(profile)
    rows = []
    for item in postings:
        url = str(item.get("url") or "").strip()
        if not url.startswith("https://") or is_blocked_source(url):
            continue
        location = clean_text(item.get("location"))
        place = normalize_text(location)
        mode = str(item.get("workplace_type") or "") or ("remote" if item.get("is_remote") is True else "")
        rows.append((not any(city in place for city in cities), {
            "title": clean_text(item.get("title")), "company_name": clean_text(item.get("company")), "url": url,
            "location": location, "remote_hint": "" if mode == "onsite_or_remote" else mode,
            "posted": str(item.get("posted_at") or "")[:10],
            "valid_through": str(item.get("application_deadline") or ""), "source": SOURCE_ID,
            "index_row": int(item["row"]), "needs_text": item.get("ats_type") in TEXT_SOURCES,
        }))
    rows.sort(key=lambda row: row[1]["posted"], reverse=True)
    rows.sort(key=lambda row: (row[0], not matches(row[1]["title"])))
    taken: dict[str, int] = {}
    seen: set[tuple[str, str, str]] = set()
    chosen = []
    for away, row in rows:
        company = row["company_name"].casefold()
        key = (company, row["title"].casefold(), row["location"].casefold())
        if key in seen or taken.get(company, 0) >= per_company:
            continue
        seen.add(key)
        taken[company] = taken.get(company, 0) + 1
        chosen.append((away, row))
    # Counted after the copies and the employer limit, so dropped postings cannot push out other cities.
    enough = sum(not away for away, _row in chosen) >= ENOUGH_IN_CITIES
    if enough and not whole_country and not is_remote_required(profile.get("criteria")):
        chosen = [(away, row) for away, row in chosen if not away or _open_place(row)]
    return [row for _away, row in chosen[:limit]]


def text_positions(rows: Iterable[dict[str, Any]]) -> list[int]:
    """File positions of the rows whose page cannot be read without a browser."""
    return [row["index_row"] for row in rows if row["needs_text"]]


def with_texts(rows: Iterable[dict[str, Any]], texts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows with the index's own text where it was read. The snapshot changes daily, so a text counts only while its
    file position still holds the same posting."""
    by_posting = {(int(item["row"]), str(item["url"]).strip()): str(item["description"] or "") for item in texts}
    out = []
    for row in rows:
        public = {key: value for key, value in row.items() if key != "needs_text"}
        if text := by_posting.get((row["index_row"], row["url"])):
            public["description"] = text
        out.append(public)
    return out
