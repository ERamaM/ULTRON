"""The local map of employers: which boards publish which roles in which places, kept on the user's machine.

Stapply publishes one file per applicant system every day. ULTRON reads only the columns that choosing needs (title,
employer, place, link and dates, no posting text; about 140 MB in all) and writes them in one local file, ordered by
remote work, area, country and role so a profile finds its postings at once. Employers change slowly, so the map serves
every search for days; the postings themselves are read live from the employers' boards (``toolkit.find``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ultron.core.discovery.localization_data import ISO_COUNTRIES
from ultron.core.feeds.open_index import (
    EMPLOYER_SOURCES,
    EUROPE_PLACE,
    REGION_PLACE,
    REMOTE_PLACE,
    IndexQuery,
    open_countries,
    open_to_europe,
    title_condition,
    title_terms,
)
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.geography import location_scope, profile_home_countries
from ultron.core.rules.role_matching import shared_role_nouns
from ultron.core.rules.term_matching import normalize_text

SOURCE_BASE = "https://storage.stapply.ai/jobs/v1"
ROW_GROUP = 8_192  # small groups let a query skip almost the whole file

_PLACE = "lower(coalesce(location, ''))"
_REMOTE = (f"(coalesce(is_remote, false) OR coalesce(workplace_type, '') = 'remote' OR (is_remote IS NULL "
           f"AND workplace_type IS NULL AND (regexp_matches({_PLACE}, '{REMOTE_PLACE}') "
           f"OR (country_iso IS NULL AND regexp_matches({_PLACE}, '{REGION_PLACE}')))))")
_AREA = f"CASE WHEN region = 'Europe' OR regexp_matches({_PLACE}, '{EUROPE_PLACE}') THEN 'Europe' ELSE coalesce(region, '') END"
# The main part of the title with its words reversed, so "Senior Account Executive" and "Enterprise Account Executive
# (DACH)" sort together.
_MAIN_TITLE = r"regexp_replace(split_part(split_part(split_part(title, ' - ', 1), ' | ', 1), ',', 1), '\([^)]*\)', ' ', 'g')"
_ROLE_ORDER = f"array_to_string(list_reverse(regexp_extract_all(strip_accents(lower({_MAIN_TITLE})), '[a-z0-9+#]+')), ' ')"


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def map_sources(manifest: Mapping[str, Any]) -> list[str]:
    """The files of the accepted applicant systems that the publisher's ``manifest`` lists today.

    The addresses are ULTRON's own: the manifest only says which systems have a file.
    """
    listed = manifest.get("by_ats")
    listed = listed if isinstance(listed, Mapping) else {}
    return [f"{SOURCE_BASE}/{name}/jobs.parquet" for name in EMPLOYER_SOURCES if name in listed]


def build_sql(sources: Iterable[str], target: str) -> str:
    """The DuckDB statement that writes the map of ``sources`` to ``target``: ULTRON's own addresses and path."""
    vendors = ", ".join(f"'{name}'" for name in EMPLOYER_SOURCES)
    files = ", ".join(_quoted(source) for source in sources)
    return f"""
        COPY (
            SELECT title, company, location, url, coalesce(country_iso, '') AS country, {_AREA} AS area, {_REMOTE} AS remote,
                   is_remote, workplace_type, left(CAST(posted_at AS VARCHAR), 10) AS posted_at,
                   left(CAST(application_deadline AS VARCHAR), 10) AS application_deadline, ats_type
            FROM read_parquet([{files}], union_by_name = true)
            WHERE is_stale IS NOT TRUE AND ats_type IN ({vendors}) AND starts_with(url, 'https://')
            ORDER BY remote, area, country, {_ROLE_ORDER}, company
        ) TO {_quoted(target)} (FORMAT parquet, COMPRESSION zstd, COMPRESSION_LEVEL 12, ROW_GROUP_SIZE {ROW_GROUP})"""


def family_noun_groups(profile: Mapping[str, Any]) -> list[tuple[str, ...]]:
    """Word groups wider than the profile's titles: the noun they share, for a market with few postings."""
    criteria = profile.get("criteria") or {}
    return [(noun,) for noun in shared_role_nouns((*(criteria.get("target_titles") or ()), *(criteria.get("role_focus_terms") or ())))]


def index_queries(profile: Mapping[str, Any], groups: list[tuple[str, ...]] | None = None) -> list[IndexQuery]:
    """The first pass for ``profile``: one query per contiguous part of the index, none without a role or a place.

    ``groups`` replaces the word groups of the profile's titles.
    """
    criteria = profile.get("criteria") or {}
    groups = title_terms(profile) if groups is None else groups
    scope = [normalize_text(place) for place in location_scope(profile)["preferred"]]
    homes = list(dict.fromkeys(ISO_COUNTRIES[c] for c in profile_home_countries(criteria) if c in ISO_COUNTRIES))
    countries, europe = open_countries(scope), open_to_europe(scope)
    if not groups:
        return []
    parts: list[tuple[str, tuple[Any, ...]]] = []
    for home in homes:
        parts.append(("remote AND country = ?", (home,)))
        # A posting that does not say whether it is remote may still be; its text decides.
        unstated = " AND is_remote IS NULL AND workplace_type IS NULL" if is_remote_required(criteria) else ""
        parts.append((f"NOT remote AND country = ?{unstated}", (home,)))
    if europe:
        parts.append(("remote AND area = 'Europe'", ()))
    parts.extend(("remote AND country = ?", (code,)) for code in countries if code not in homes)
    if parts and (europe or countries):
        # Postings that name no country; those of another region are left to the profile's place rules.
        parts.append(("remote AND country = '' AND area <> 'Europe'" if countries
                      else "remote AND country = '' AND area = ''", ()))
    titles, words = title_condition(groups)
    return [IndexQuery(f"{where} AND ({titles})", (*params, *words)) for where, params in parts]
