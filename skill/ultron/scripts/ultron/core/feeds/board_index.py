"""ULTRON's compact board index: the employer postings of the public snapshot, arranged so one search reads a few MB.

The public snapshot (``core.feeds.open_index``) is ordered by applicant system, so the postings of one country are spread
over the whole file and a first search downloads hundreds of MB. The compact index keeps only what choosing needs
(title, employer, place, link and dates, no posting text) and orders it by remote work, area, country and role: the
postings a profile wants lie together. ``tools/build_board_index.py`` builds it once a day; the text of a posting comes
from its own page, which also shows that it is still open.
"""

from __future__ import annotations

from collections.abc import Mapping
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
from ultron.core.rules.term_matching import normalize_text

INDEX_URL = "https://github.com/ERamaM/ULTRON/releases/download/board-index/board-index.parquet"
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


def build_sql(source: str, target: str) -> str:
    """The DuckDB statement that writes the compact index of ``source`` to ``target``. Both are the builder's own paths."""
    vendors = ", ".join(f"'{name}'" for name in EMPLOYER_SOURCES)
    return f"""
        COPY (
            SELECT title, company, location, url, coalesce(country_iso, '') AS country, {_AREA} AS area, {_REMOTE} AS remote,
                   is_remote, workplace_type, left(CAST(posted_at AS VARCHAR), 10) AS posted_at,
                   left(CAST(application_deadline AS VARCHAR), 10) AS application_deadline, ats_type
            FROM read_parquet('{source}')
            WHERE is_stale IS NOT TRUE AND ats_type IN ({vendors}) AND starts_with(url, 'https://')
            ORDER BY remote, area, country, {_ROLE_ORDER}, company
        ) TO '{target}' (FORMAT parquet, COMPRESSION zstd, COMPRESSION_LEVEL 12, ROW_GROUP_SIZE {ROW_GROUP})"""


def index_queries(profile: Mapping[str, Any]) -> list[IndexQuery]:
    """The first pass for ``profile``: one query per contiguous part of the index, none without a role or a place."""
    criteria = profile.get("criteria") or {}
    groups = title_terms(profile)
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
