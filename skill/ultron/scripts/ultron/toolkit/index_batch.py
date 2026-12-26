"""``ultron index``: the public employer-board index as dossiers to judge at once, before any page is opened.

A search that reads every page first keeps the agent waiting for postings it will discard. The index already has the
text of each posting (``core.feeds.open_index``), so the agent judges first and ``inspect`` opens only what it keeps.
Batches are ordered by fit; the text of a batch is read when that batch is asked for.
"""

from __future__ import annotations

from typing import Any

from ultron.core import presets
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.extractors.jsonld import valid_through_expired
from ultron.core.feeds.open_index import SOURCE_ID, home_cities, outside_home_cities
from ultron.core.ranker.lexical import LexicalRanker
from ultron.core.rules.language_requirements import has_required_language_conflict
from ultron.infra.remote_parquet import RemoteParquetError
from ultron.stages.open_index import open_index_rows, read_texts
from ultron.stages.watch import as_postings, location_matches
from ultron.toolkit.dossier import geo_excerpt, role_excerpt, salary
from ultron.toolkit.inspect import cache_postings, run_context
from ultron.toolkit.search import flag_memory, listed_cache_row, listed_row

DEFAULT_BATCH = 60
MAX_BATCH = 100
MAX_RANKED = 600  # postings past this rank almost never fit


def _with_text(dossier: dict, text: str, profile: dict) -> dict:
    out = {key: value for key, value in dossier.items() if value and key != "source"}
    if not text:
        return out
    out["geo_excerpt"] = geo_excerpt(text)
    out["role_excerpt"] = role_excerpt(text, detail=False, profile=profile)
    if pay := salary(text):
        out["salary"] = pay
    if has_required_language_conflict(text, (profile.get("criteria") or {}).get("spoken_languages")):
        out["required_language_mismatch"] = True
    return out


def _cache_row(dossier: dict, facts: dict) -> dict:
    """The inspect-cache row with the date and pay of the index, which stand when the page cannot be read."""
    row = listed_cache_row(dossier, set())
    known = {"posting_date": facts.get("posted"), "salary": facts.get("salary")}
    return {**row, "job": {**row["job"], **{key: value for key, value in known.items() if value}}}


def ranked_listings(profile_slug: str, profile: dict, rows: list[dict], *, new_only: bool = False) -> list[dict]:
    """The dossiers of index ``rows`` that ``profile`` may apply to, best fit first, with their memory flags."""
    rows = [row for row in rows if not valid_through_expired(row["valid_through"])]
    eligible = {posting.apply_url for posting in location_matches(as_postings(rows), profile)}
    rows = [row for row in rows if row["url"] in eligible]
    in_family = RoleFamilyTitles.from_profile(profile).matches
    # Words shared by many roles ("engineer") score as much as the role itself, so the role family comes first.
    # On-site postings in the rest of the country come after those in the profile's own cities.
    cities = home_cities(profile)
    away = {row["url"] for row in rows if outside_home_cities(row, cities)}
    dossiers = sorted(LexicalRanker(profile).ordered([listed_row(row, SOURCE_ID) for row in rows]),
                      key=lambda dossier: (not in_family(dossier["title"]), dossier["url"] in away))
    flag_memory(profile_slug, dossiers)
    if new_only:
        dossiers = [dossier for dossier in dossiers if dossier["memory"] == "new"]
    return dossiers[:MAX_RANKED]  # after the memory filter, so a repeated search reaches new postings


def index_batch(profile_slug: str, *, limit: int = DEFAULT_BATCH, offset: int = 0, new_only: bool = False,
                preset: str = presets.DEFAULT_PRESET) -> dict[str, Any]:
    """The postings from ``offset`` on, best fit first, with their text. They are ``listed``: open in the last daily
    snapshot, not checked today."""
    profile = run_context(profile_slug, preset)["profile_snapshot"]
    status, rows = open_index_rows(profile, broad=True)
    by_url = {row["url"]: row for row in rows}
    dossiers = ranked_listings(profile_slug, profile, rows, new_only=new_only)
    batch = dossiers[offset:offset + limit]
    chosen = [by_url[dossier["url"]] for dossier in batch]
    try:
        texts = [row["description"] for row in read_texts(chosen)]
    except RemoteParquetError as exc:
        status = {**status, "status": "partial", "text_error": str(exc)}
        texts = [row.get("description", "") for row in chosen]
    judged = [_with_text(dossier, text, profile) for dossier, text in zip(batch, texts, strict=True)]
    cache_postings(profile_slug, [_cache_row(dossier, facts) for dossier, facts in zip(batch, judged, strict=True)])
    end = offset + len(batch)
    return {"profile": profile_slug, **status, "total": len(dossiers), "offset": offset, "returned": len(batch),
            "next_offset": end if end < len(dossiers) else None,
            "dossiers": judged}
