"""Final shortlist ranking, cross-source deduplication, and title normalization."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, date, datetime

from ultron.core.feeds.attribution import credited_source
from ultron.core.models import COMPANY_NOT_FOUND, LOCATION_NOT_SHOWN, TITLE_NOT_FOUND, FinalRow
from ultron.core.ranker.match_score import LOWER_BAND
from ultron.core.rules.geo_eu import EU_COUNTRY_TERMS, SPAIN_LOCALITY_TERMS, US_CITY_TERMS

_TITLE_NOISE_RE = re.compile(r"\(([^)]*)\)|\[([^\]]*)\]")
_TITLE_MODE_RE = re.compile(r"\b(remote|remoto|hybrid|hibrido|teletrabajo)\b")
# Parenthetical words that only describe work mode, contract, gender tag or region, never the role itself.
_TITLE_NOISE_TOKENS = frozenset(
    {
        *("remote", "remoto", "hybrid", "hibrido", "teletrabajo", "onsite", "on", "site", "office", "fully"),
        *("full", "part", "time", "contract", "permanent", "first", "friendly", "only", "or", "and", "in"),
        *("m", "f", "w", "d", "x", "h", "mwd", "mfd", "fmd", "all", "genders", "gender"),
        *("eu", "europe", "emea", "eea", "uk", "us", "usa", "worldwide", "global", "anywhere", "latam", "apac"),
    }
)
_TITLE_PLACE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(term) for term in (*EU_COUNTRY_TERMS, *SPAIN_LOCALITY_TERMS, *US_CITY_TERMS)) + r")\b"
)
_TITLE_TOKEN_SPLIT_RE = re.compile(r"[\W_]+")  # Unicode-aware: non-ASCII letters count as words too


def _replace_title_parenthetical(match: re.Match[str]) -> str:
    """Drop a parenthetical made only of work-mode/region noise; otherwise keep its words."""
    content = match.group(1) if match.group(1) is not None else match.group(2)
    tokens = _TITLE_TOKEN_SPLIT_RE.split(_TITLE_PLACE_RE.sub(" ", content))
    if all(token in _TITLE_NOISE_TOKENS for token in tokens if token):
        return " "
    return f" {re.sub(r'[,;:/|]+', ' ', content)} "
_VERDICT_RANK = {"keep": 0, "unsure": 1}
_ELIGIBILITY_RANK = {"confirmed": 0, "high": 1, "medium": 2, "unknown": 3}


def normalize_title_for_dedup(title: str) -> str:
    """Collapse title variants that only differ by mode/noise/accents."""
    folded = unicodedata.normalize("NFKD", str(title or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    low = _TITLE_NOISE_RE.sub(_replace_title_parenthetical, folded.lower())
    low = _TITLE_MODE_RE.sub(" ", low)
    return re.sub(r"\s+", " ", low).strip(" -–—|,")


_UNKNOWN_LOCATIONS = ("", LOCATION_NOT_SHOWN)


class RoleIdentityIndex:
    """Own the arrival-based identities shared by capacity and final deduplication."""

    def __init__(self, *, references: Mapping[int, str] | None = None) -> None:
        self._references = references or {}
        self._urls: dict[str, str] = {}
        self._roles: dict[tuple[str, str, str], dict[str, str]] = {}
        self._count = 0

    @staticmethod
    def _keys(row: FinalRow) -> tuple[str, tuple[str, str] | None, str]:
        url_key = str(row.apply_url or "").strip().lower()
        company_key = str(row.company or "").strip().lower()
        title_key = normalize_title_for_dedup(row.title)
        location_key = str(row.location or "").strip().lower()
        dedup_eligible = (
            bool(company_key) and company_key != COMPANY_NOT_FOUND and bool(title_key) and title_key != TITLE_NOT_FOUND
        )
        return url_key, (company_key, title_key) if dedup_eligible else None, location_key

    def _index_keys(self, row: FinalRow) -> tuple[str, tuple[str, str, str] | None, str]:
        url, role, location = self._keys(row)
        return url, (*role, self._references.get(id(row), "")) if role else None, location

    def group_key(self, row: FinalRow) -> str | None:
        """Return an existing deduplication group key matching ``row``, or None."""
        return self._group_key(*self._index_keys(row))

    def _group_key(self, url: str, role: tuple[str, str, str] | None, location: str) -> str | None:
        if url and url in self._urls:
            return self._urls[url]
        locations = self._roles.get(role) if role is not None else None
        if not locations:
            return None
        if location in _UNKNOWN_LOCATIONS:
            return next(iter(locations.values()))
        return locations.get(location) or locations.get("") or locations.get(LOCATION_NOT_SHOWN)

    def add(self, row: FinalRow) -> bool:
        """Register ``row`` and return True, or return False if already seen."""
        url, role, location = self._index_keys(row)
        existing = self._group_key(url, role, location)
        if existing is not None:
            if url:
                self._urls[url] = existing
            if role is not None and location not in _UNKNOWN_LOCATIONS:
                self._bind_location(role, location, existing)
            return False
        group = str(self._count)
        self._count += 1
        if url:
            self._urls[url] = group
        if role is not None:
            self._roles.setdefault(role, {})[location] = group
        return True

    def _bind_location(self, role: tuple[str, str, str], location: str, group: str) -> None:
        locations = self._roles.get(role, {})
        for unknown in _UNKNOWN_LOCATIONS:
            if locations.get(unknown) == group:
                # Bind the provisional group to its first known location. Another city stays its own vacancy.
                del locations[unknown]
                locations[location] = group
                return

    @property
    def unique_count(self) -> int:
        """Return the number of distinct job groups indexed so far."""
        return self._count


# A posting the agent opened and judged itself (scout verified find) leads its duplicate group and the shortlist.
VERIFIED_FOUND_BY = "agent_verified"


def _tier(row: FinalRow) -> int:
    return 0 if row.found_by == VERIFIED_FOUND_BY else 1


def _duplicate_quality(row: FinalRow, agent_keeps: Collection[int]) -> tuple[int, bool, int, bool, int, int, float, bool]:
    # Verified scout finds and agent keeps lead their groups before inferred ranking signals.
    # A posting on a job source's own site (a Himalayas listing kept for want of an employer link) yields to the
    # employer's posting of the same job.
    return (
        _tier(row),
        id(row) not in agent_keeps,
        _VERDICT_RANK.get(row.evaluation_verdict, 2),
        bool(credited_source(row.apply_url)),
        _priority(row),
        _ELIGIBILITY_RANK.get(row.eligibility, 4),
        -row.match_score if row.match_score is not None else float("inf"),
        str(row.location or "").strip().lower() in {"", LOCATION_NOT_SHOWN},
    )


def _distinct_openings(rows: list[FinalRow], references: Mapping[int, str] | None) -> dict[int, str]:
    """Partition a role only when every source for it has an independently confirmed reference."""
    if not references:
        return {}
    roles = {id(row): RoleIdentityIndex._keys(row)[1] for row in rows}
    ambiguous = {role for key, role in roles.items() if not references.get(key)}
    return {key: references[key] for key, role in roles.items() if role and role not in ambiguous}


def dedupe_final_rows(
    rows: list[FinalRow], *, merge_locations: bool = False, remote_rows: Collection[int] = frozenset(),
    home_rank: Callable[[FinalRow], tuple[int, ...]] | None = None, agent_keeps: set[int] | None = None,
    opening_references: Mapping[int, str] | None = None,
) -> tuple[list[FinalRow], list[FinalRow]]:
    """Keep each group's best row in its first arrival's position.

    Two verified finds of the agent at different posting URLs are never merged: it opened and judged each.
    In a sweep, a row confirmed by the agent (its id in ``agent_keeps``) leads an otherwise heuristic group.
    When a provider-confirmed requisition keeps the employer-verified variant, its keep inherits the ranking tier
    through ``agent_keeps``. The survivor retains its own evaluation and evidence.

    The location variants of one posting (same company, title and board, one listing per city or country)
    also collapse into one row that lists every location when they are remote postings (``remote_rows`` holds
    their ``id()``), or for any posting with ``merge_locations`` (remote-only profiles). Otherwise each city of
    an on-site job stays a row. Among variants of equal quality, the one with the lowest ``home_rank`` (the best
    match for the profile's homes, such as the "Remote - Germany" copy for a Germany profile) represents the group, so
    its own title, location and link lead the row.
    """
    agent_keeps = set() if agent_keeps is None else agent_keeps
    kept: list[FinalRow] = []
    duplicates: list[FinalRow] = []
    identities = RoleIdentityIndex(references=_distinct_openings(rows, opening_references))
    positions: list[int] = []  # index group -> position in ``kept``
    for row in rows:
        group = identities.group_key(row)
        if group is None:
            identities.add(row)
            positions.append(len(kept))
            kept.append(row)
            continue
        at = positions[int(group)]
        if _both_verified_apart(row, kept[at]):
            kept.append(row)  # the agent opened both postings and judged each: two vacancies, not one
            continue
        identities.add(row)
        if _duplicate_quality(row, agent_keeps) < _duplicate_quality(kept[at], agent_keeps):
            duplicates.append(kept[at])
            kept[at] = row
        else:
            duplicates.append(row)
    kept, merged = _merge_location_variants(kept, lambda row: merge_locations or id(row) in remote_rows,
                                            home_rank or (lambda _row: ()), agent_keeps)
    duplicates.extend(merged)
    return kept, duplicates


def _both_verified_apart(row: FinalRow, other: FinalRow) -> bool:
    """Two verified finds at different posting URLs (same title and company, such as two openings)."""
    return (row.found_by == VERIFIED_FOUND_BY and other.found_by == VERIFIED_FOUND_BY
            and row.apply_url != other.apply_url)


_MAX_LISTED_LOCATIONS = 10
# The merged list reads at most this much of each variant's location and counts at most this many places:
# location fields come from fetched pages and are not capped at extraction (Codex security review of #223).
_LOCATION_FIELD_CHARS = 2_000
_MAX_COUNTED_PLACES = 200


def _posting_key(row: FinalRow) -> tuple[str, str, str] | None:
    """Company, title and verified board, or ``None`` when the row may not merge.

    Only a vendor-API row names its board in ``source_key`` ("vendor:board"), queried from the vendor's own
    API. Any other row (web hits share ``source_key="web_search"``, and tenants of one ATS host share the host)
    never merges, so one site or tenant cannot displace another's posting.
    """
    _url, role, _location = RoleIdentityIndex._keys(row)
    source = str(row.source_key or "").strip().lower()
    if role is None or row.found_by == VERIFIED_FOUND_BY or row.source_type != "ats_api" or ":" not in source:
        return None
    return (*role, source)


def _listed_locations(best: FinalRow, rows: list[FinalRow]) -> str:
    """Every distinct place of the variants, the representative's first ("Germany; Austria" and "Germany" list
    Germany once)."""
    return list_locations([best.location, *(row.location for row in rows)])


def list_locations(fields: Iterable[str]) -> str:
    """Every distinct place of the location ``fields``, the first field's first, at most ``_MAX_LISTED_LOCATIONS``
    shown ("Germany; Austria (+3 more)"); the first field unchanged when none names a place."""
    fields = list(fields)
    places: dict[str, str] = {}
    for field in fields:
        for part in str(field or "")[:_LOCATION_FIELD_CHARS].split(";"):
            place = part.strip()
            if place and place != LOCATION_NOT_SHOWN and len(places) < _MAX_COUNTED_PLACES:
                places.setdefault(place.casefold(), place)
    locations = list(places.values())
    if not locations:
        return str(fields[0] if fields else "")
    extra = len(locations) - _MAX_LISTED_LOCATIONS
    return "; ".join(locations[:_MAX_LISTED_LOCATIONS]) + (f" (+{extra} more)" if extra > 0 else "")


def _location_group_key(row: FinalRow, merge_locations: bool) -> tuple[str, str, str] | None:
    if row.provider_job_key and row.source_type == "ats_api" and row.found_by != VERIFIED_FOUND_BY:
        # Keep separately listed on-site locations unless the profile permits a merge. The title is part of the key:
        # an employer may reuse one internal job for different openings (Canonical lists "Cost Accounting Manager"
        # and "Revenue Accounting Manager" under one Greenhouse internal job), and those are two vacancies.
        # The first element stays empty: it marks a provider-key group, where a confirmed employer wins.
        location = "" if merge_locations else str(row.location or "").strip().casefold()
        return "", f"{row.provider_job_key}|{normalize_title_for_dedup(row.title)}", location
    return _posting_key(row) if merge_locations else None


def _merge_location_variants(
    rows: list[FinalRow], mergeable: Callable[[FinalRow], bool], home_rank: Callable[[FinalRow], tuple[int, ...]],
    agent_keeps: set[int],
) -> tuple[list[FinalRow], list[FinalRow]]:
    groups: dict[tuple[str, str, str], list[FinalRow]] = {}
    order: list[tuple[str, str, str] | int] = []
    for index, row in enumerate(rows):
        key = _location_group_key(row, mergeable(row))
        if key is None:
            order.append(index)
        elif key in groups:
            groups[key].append(row)
        else:
            groups[key] = [row]
            order.append(key)
    kept: list[FinalRow] = []
    duplicates: list[FinalRow] = []
    for item in order:
        if isinstance(item, int):
            kept.append(rows[item])
            continue
        members = groups[item]
        # Ties go to the variant that best matches the profile's homes, then the smallest apply_url, not the first
        # arrival, so the same row represents the posting in every run whatever order the board lists the cities
        # in (the ledger tracks it as one job). Campaign C26: "Remote - Portugal" (location "Spain; Portugal") won
        # over "Remote - Spain" on the URL alone, as both named Spain.
        best = min(members, key=lambda member: (
            not item[0] and member.unverified_employer, _duplicate_quality(member, agent_keeps),
            home_rank(member), str(member.apply_url),
        ))
        if len(members) > 1:
            if not item[0] and best.evaluation_verdict == "keep" and any(id(row) in agent_keeps for row in members):
                agent_keeps.add(id(best))
            # In place: callers track rows by identity (finalize maps each row back to its posting).
            best.location = _listed_locations(best, members)
        kept.append(best)
        duplicates.extend(member for member in members if member is not best)
    return kept, duplicates


_BAND_RANK = {"strong": 0, "good": 1, "borderline": 2, "ineligible": 3, None: 2}
_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _tie_breaks(row: FinalRow) -> tuple[int, int]:
    """Rows tied on score: more profile signals first, then the newest posting (campaign E13/E14: most rows score
    100, so they were ordered by company name)."""
    newest = 0
    for value in (row.published_at, row.updated_at, row.first_seen):
        match = _ISO_DATE_RE.match(str(value or ""))
        if match:
            year, month, day = (int(part) for part in match.groups())
            newest = year * 10000 + month * 100 + day
            break
    return -len(row.fit_signals or ()), -newest


# A posting published longer ago than this is probably filled: it is flagged, drops one match band and ranks after the
# fresh rows of its new band and verdict, but stays (the finance runs of 2026-12-10 kept a "Revenue Accounting Manager"
# published in June 2024 with nothing to show its age; A/B session ab-fs2 ranked postings from 2019 to 2025 strong
# with match_score 100).
STALE_POSTING_DAYS = 120
STALE_NOTE = "may be filled"


def posted_days_ago(row: FinalRow, today: date) -> int | None:
    """Days from the posting's verified publication date (``published_at``) to ``today``, or ``None`` without one."""
    published = _source_date(row.published_at)
    return (today - published).days if published is not None else None


def _source_date(value: str | None) -> date | None:
    match = _ISO_DATE_RE.match(value or "")
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _flag_stale(row: FinalRow, today: date) -> bool:
    """Whether ``row`` is stale; a stale row's ``freshness`` gets the posting's age, and its band drops one step, once."""
    days = posted_days_ago(row, today)
    if days is None or days <= STALE_POSTING_DAYS:
        return False
    # A third-party listing can be refreshed without an employer taking any action.
    updated = None if credited_source(row.apply_url) else _source_date(row.updated_at)
    if updated is not None and updated <= today:
        days = min(days, (today - updated).days)
        if days <= STALE_POSTING_DAYS:
            return False
    if STALE_NOTE not in row.freshness:
        row.freshness = f"{row.freshness} ({days} days ago, {STALE_NOTE})"
        row.match_band = LOWER_BAND.get(row.match_band, row.match_band)
    return True


def _priority(row: FinalRow) -> int:
    return row.priority if row.priority is not None else 2


def rank_final_rows(
    rows: list[FinalRow], *, use_match_score: bool = False, today: date | None = None,
    agent_keeps: Collection[int] = frozenset(),
) -> list[FinalRow]:
    """Deterministically rank rows, optionally activating score-v1 ordering.

    With score-v1 ordering, a row whose last source activity was more than ``STALE_POSTING_DAYS`` before ``today`` (default: the current
    UTC date) is flagged in its ``freshness``, drops one match band and ranks after the fresh rows of that band and
    verdict. A recent employer-side update can preserve an older publication's band. A posting on a job source's own site (``credited_source``) ranks after the employer-hosted rows tied with it.

    ``agent_keeps`` holds the ``id()`` of the rows the agent read and kept. Each of them ranks before every row
    the agent did not confirm (never judged, or left unsure), whatever their bands and scores, unless its band is
    ``ineligible``: the agent read the whole posting, while an unjudged keep only matched words, and heuristic
    scores saturate at 100 (A/B session fs1: unjudged keeps filled the top 25 and the role cap cut 10 of 65 agent
    keeps). Among them the agent's ``priority`` decides first, because a keep only says that the posting passes the
    profile (A/B session ix-mat: every keep scored 96 or 100, and plant-design roles filled the top 10 above the
    product-development ones). Without agent keeps the order is unchanged.
    """
    today = today if today is not None else datetime.now(UTC).date()
    stale = {id(row) for row in rows if use_match_score and _flag_stale(row, today)}

    def agent_tier(row: FinalRow) -> int:
        return 0 if id(row) in agent_keeps and row.match_band != "ineligible" else 1

    def key(row: FinalRow) -> tuple:
        if not use_match_score:
            return (
                agent_tier(row),
                _VERDICT_RANK.get(row.evaluation_verdict, 2),
                _ELIGIBILITY_RANK.get(row.eligibility, 4),
                0 if row.match_score is not None else 1,
                -(row.match_score or 0),
                *_tie_breaks(row),
                row.company.casefold(),
                row.title.casefold(),
                row.apply_url,
            )
        # Within a band, a keep comes before an unsure: scores saturate at 100, so a row the agent left unsure
        # (eligibility unknown) would otherwise outrank confirmed keeps of the same band.
        tier = agent_tier(row)
        return (
            tier,
            _priority(row) if tier == 0 else 0,
            _BAND_RANK.get(row.match_band, 2),
            _VERDICT_RANK.get(row.evaluation_verdict, 2),
            id(row) in stale,
            -(row.match_score if row.match_score is not None else 50),
            # A posting on a job source's own site ranks after the employers' postings of its band, verdict and
            # score: an aggregator's fields are second-hand (A/B session fs1: Himalayas rows held most of the top 10).
            bool(credited_source(row.apply_url)),
            _ELIGIBILITY_RANK.get(row.eligibility, 4),
            *_tie_breaks(row),
            row.company.casefold(),
            row.title.casefold(),
            row.apply_url,
        )

    return sorted(
        rows,
        key=key,
    )


def rank_scout_rows(rows: list[FinalRow]) -> list[FinalRow]:
    """Order a saved shortlist the way the agent judged it.

    The agent's verified finds come first (tier 0), then any other row. Within a tier every ``keep`` comes before
    every ``unsure``, then the agent's priority (none reads as 2), then the order the agent sent the rows in, best
    first. ULTRON's own score never reorders what the agent ranked.
    """
    position = {id(row): index for index, row in enumerate(rows)}
    return sorted(rows, key=lambda row: (
        _tier(row),
        _VERDICT_RANK.get(row.evaluation_verdict, 2),
        _priority(row),
        position[id(row)],
    ))
