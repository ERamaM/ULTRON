"""Final shortlist ranking, cross-source deduplication, and title normalization."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection

from ultron.core.models import COMPANY_NOT_FOUND, LOCATION_NOT_SHOWN, TITLE_NOT_FOUND, FinalRow
from ultron.core.rules.geo_eu import EU_COUNTRY_TERMS, SPAIN_LOCALITY_TERMS, US_CITY_TERMS
from ultron.core.rules.term_matching import find_terms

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


class RoleIdentityIndex:
    """Own the arrival-based identities shared by capacity and final deduplication."""

    def __init__(self) -> None:
        self._urls: dict[str, str] = {}
        self._roles: dict[tuple[str, str], dict[str, str]] = {}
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

    def group_key(self, row: FinalRow) -> str | None:
        """Return an existing deduplication group key matching ``row``, or None."""
        url, role, location = self._keys(row)
        if url and url in self._urls:
            return self._urls[url]
        locations = self._roles.get(role) if role is not None else None
        if locations:
            if not location or location == LOCATION_NOT_SHOWN:
                return next(iter(locations.values()))
            return locations.get(location)
        return None

    def add(self, row: FinalRow) -> bool:
        """Register ``row`` and return True, or return False if already seen."""
        if self.group_key(row) is not None:
            return False
        group = str(self._count)
        self._count += 1
        url, role, location = self._keys(row)
        if url:
            self._urls[url] = group
        if role is not None:
            self._roles.setdefault(role, {})[location] = group
        return True

    @property
    def unique_count(self) -> int:
        """Return the number of distinct job groups indexed so far."""
        return self._count


# A posting the agent opened and judged itself (scout verified find) leads its duplicate group and the shortlist.
VERIFIED_FOUND_BY = "agent_verified"


def _tier(row: FinalRow) -> int:
    return 0 if row.found_by == VERIFIED_FOUND_BY else 1


def _duplicate_quality(row: FinalRow) -> tuple[int, int, int, int, float, bool]:
    # A verified find wins its group; then the agent's scout priority comes before the heuristic signals. Sweep rows
    # have no ``found_by`` and no priority, so they all tie on the first two keys and sweep results do not change.
    return (
        _tier(row),
        _VERDICT_RANK.get(row.evaluation_verdict, 2),
        row.priority if row.priority is not None else 2,
        _ELIGIBILITY_RANK.get(row.eligibility, 4),
        -row.match_score if row.match_score is not None else float("inf"),
        str(row.location or "").strip().lower() in {"", LOCATION_NOT_SHOWN},
    )


def dedupe_final_rows(
    rows: list[FinalRow], *, merge_locations: bool = False, remote_rows: Collection[int] = frozenset(),
    home_rank: Callable[[FinalRow], tuple[int, ...]] | None = None,
) -> tuple[list[FinalRow], list[FinalRow]]:
    """Keep each group's best row in its first arrival's position.

    Two verified finds of the agent at different posting URLs are never merged: it opened and judged each.

    The location variants of one posting (same company, title and board, one listing per city or country)
    also collapse into one row that lists every location when they are remote postings (``remote_rows`` holds
    their ``id()``), or for any posting with ``merge_locations`` (remote-only profiles). Otherwise each city of
    an on-site job stays a row. Among variants of equal quality, the one with the lowest ``home_rank`` (the best
    match for the profile's homes, such as the "Remote - Germany" copy for a Germany profile) represents the group, so
    its own title, location and link lead the row.
    """
    kept: list[FinalRow] = []
    duplicates: list[FinalRow] = []
    identities = RoleIdentityIndex()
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
        elif _duplicate_quality(row) < _duplicate_quality(kept[at]):
            duplicates.append(kept[at])
            kept[at] = row
        else:
            duplicates.append(row)
    kept, merged = _merge_location_variants(kept, lambda row: merge_locations or id(row) in remote_rows,
                                            home_rank or (lambda _row: ()))
    duplicates.extend(merged)
    return kept, duplicates


def _both_verified_apart(row: FinalRow, other: FinalRow) -> bool:
    """Two verified finds at different posting URLs (same title and company, such as two openings)."""
    return (row.found_by == VERIFIED_FOUND_BY and other.found_by == VERIFIED_FOUND_BY
            and row.apply_url != other.apply_url)


_MAX_LISTED_LOCATIONS = 10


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
    places: dict[str, str] = {}
    for row in (best, *rows):
        for part in str(row.location or "").split(";"):
            place = part.strip()
            if place and place != LOCATION_NOT_SHOWN:
                places.setdefault(place.casefold(), place)
    locations = list(places.values())
    if not locations:
        return best.location
    extra = len(locations) - _MAX_LISTED_LOCATIONS
    return "; ".join(locations[:_MAX_LISTED_LOCATIONS]) + (f" (+{extra} more)" if extra > 0 else "")


def _merge_location_variants(
    rows: list[FinalRow], mergeable: Callable[[FinalRow], bool], home_rank: Callable[[FinalRow], tuple[int, ...]],
) -> tuple[list[FinalRow], list[FinalRow]]:
    groups: dict[tuple[str, str, str], list[FinalRow]] = {}
    order: list[tuple[str, str, str] | int] = []
    for index, row in enumerate(rows):
        key = _posting_key(row) if mergeable(row) else None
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
        best = min(members, key=lambda member: (_duplicate_quality(member), home_rank(member),
                                                str(member.apply_url)))
        if len(members) > 1:
            # In place: callers track rows by identity (finalize maps each row back to its posting).
            best.location = _listed_locations(best, members)
        kept.append(best)
        duplicates.extend(member for member in members if member is not best)
    return kept, duplicates


# Two bodies carry one posting's text when the lines they share hold this share of the shorter body's text,
# short lines (bullets) included, so shared recruitment boilerplate alone never makes two vacancies one. A
# shorter body under the minimum never matches. Only this much of each body is read.
_SAME_TEXT_SHARE = 0.8
_SAME_TEXT_MIN_CHARS = 400
_BODY_SCAN_CHARS = 20_000
# An employer name shorter than this is not looked for in a body: it would match ordinary words.
_EMPLOYER_NAME_MIN_CHARS = 3


def _body_lines(body: str) -> frozenset[str]:
    """The body's non-empty lines, whitespace collapsed and casefolded."""
    lines = (" ".join(line.split()).casefold() for line in str(body or "")[:_BODY_SCAN_CHARS].splitlines())
    return frozenset(line for line in lines if line)


def same_posting_text(body: str, other: str) -> bool:
    """Whether two posting bodies carry the same text: shared lines hold most of the shorter body's text."""
    shorter, longer = sorted((_body_lines(body), _body_lines(other)), key=lambda lines: sum(map(len, lines)))
    total = sum(map(len, shorter))
    return total >= _SAME_TEXT_MIN_CHARS and sum(map(len, shorter & longer)) >= _SAME_TEXT_SHARE * total


def merge_cross_board_copies(
    rows: list[FinalRow], body_of: Callable[[FinalRow], str],
) -> tuple[list[FinalRow], list[FinalRow]]:
    """``(kept, duplicates)``: one row for a posting a subsidiary's board copies from its parent's.

    Campaign C26: Tavily's board listed the Nebius posting it belongs to, same title and locations, its page naming
    Nebius. Two rows merge only when a vendor's API listed both, their employers differ, their titles and locations
    match, their bodies carry the same text (``same_posting_text``) and one body names the other row's employer.
    The named employer's row represents the posting, in the first copy's position: a board that copies a posting
    cannot make the page it copied name it, so a copy never displaces the original. When each body names the other
    employer, the better row represents it. Two verified finds of the agent are never merged.
    """
    kept: list[FinalRow] = []
    duplicates: list[FinalRow] = []
    seen: dict[tuple[str, str], list[int]] = {}  # (title, location) -> positions in ``kept``
    for row in rows:
        key = _cross_board_key(row)
        match = next(((position, winner) for position in seen.get(key, ())
                      if (winner := _cross_board_winner(row, kept[position], body_of)) is not None), None)
        if match is None:
            if key:
                seen.setdefault(key, []).append(len(kept))
            kept.append(row)
            continue
        position, winner = match
        duplicates.append(row if winner is kept[position] else kept[position])
        kept[position] = winner
    return kept, duplicates


def _cross_board_key(row: FinalRow) -> tuple[str, str] | None:
    """Normalized title and location of a vendor-API row, else ``None``.

    Like ``_posting_key``, only a row a vendor's own API listed for a verified board may merge, so a web page
    cannot displace a posting. A row without a known employer, title or location never merges.
    """
    _url, role, location = RoleIdentityIndex._keys(row)
    source = str(row.source_key or "").strip()
    if role is None or location in {"", LOCATION_NOT_SHOWN} or row.source_type != "ats_api" or ":" not in source:
        return None
    return role[1], location


def _names_employer(body: str, company: str) -> bool:
    """Whether ``body`` names the employer ``company`` as a whole word."""
    name = company.strip()
    return len(name) >= _EMPLOYER_NAME_MIN_CHARS and bool(find_terms(body[:_BODY_SCAN_CHARS], [name]))


def _cross_board_winner(row: FinalRow, other: FinalRow, body_of: Callable[[FinalRow], str]) -> FinalRow | None:
    """The row that represents ``row`` and ``other`` when they are one posting on two employers' boards, else None."""
    if row.company.strip().casefold() == other.company.strip().casefold():
        return None
    if row.found_by == VERIFIED_FOUND_BY and other.found_by == VERIFIED_FOUND_BY:
        return None
    body, other_body = str(body_of(row) or ""), str(body_of(other) or "")
    names_other, named_by_other = _names_employer(body, other.company), _names_employer(other_body, row.company)
    if not (names_other or named_by_other) or not same_posting_text(body, other_body):
        return None
    if names_other != named_by_other:
        return other if names_other else row
    return min((row, other), key=lambda item: (_duplicate_quality(item), str(item.apply_url)))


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


def rank_final_rows(rows: list[FinalRow], *, use_match_score: bool = False) -> list[FinalRow]:
    """Deterministically rank rows, optionally activating score-v1 ordering."""

    def key(row: FinalRow) -> tuple:
        if not use_match_score:
            return (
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
        return (
            _BAND_RANK.get(row.match_band, 2),
            _VERDICT_RANK.get(row.evaluation_verdict, 2),
            -(row.match_score if row.match_score is not None else 50),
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
        row.priority if row.priority is not None else 2,
        position[id(row)],
    ))
