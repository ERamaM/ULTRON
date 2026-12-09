"""``discover ats``: query ATS board APIs for the run's seed inventory."""

from __future__ import annotations

import re
import sqlite3
from collections import deque
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from itertools import zip_longest
from math import ceil
from urllib.parse import urlparse

from ultron import seeds as seed_store
from ultron.core.ats.clients import AtsClientError, fetch_vendor_jobs
from ultron.core.ats.clients.ashby import ASHBY_API_HOST
from ultron.core.ats.identity import seed_identity
from ultron.core.discovery.prefilter import (
    is_clearly_ineligible_at_discovery,
    passes_coarse_prefilter,
    posting_rank_score,
)
from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.models import CandidateUrl, GeoScope
from ultron.core.remote_requirement import is_remote_required, states_remote_only
from ultron.core.rules.geography import geo_scope, location_scope
from ultron.core.rules.term_matching import contains_term, normalize_text
from ultron.core.sectors import profile_sector_values
from ultron.core.text_clean import clean_text
from ultron.core.vocabulary import active_pack
from ultron.infra import home
from ultron.infra.net import HostBlocked, HttpError, RequestBudgetExceeded, URLRejected, VendorBlocked, top_hosts
from ultron.profiles.families import load_saved_profiles, related_profiles, related_profiles_by_role_word, role_family
from ultron.seeds import FEED_HINT_SOURCE_TYPE, inventory_rows, load_inventory
from ultron.seeds.inventory import confirmed_board_claims, is_unconfirmed_board
from ultron.seeds.recovery import BoardRecovery
from ultron.stages.board_listing import board_listing_fields
from ultron.stages.candidates import candidate_identity as _identity
from ultron.stages.http_factory import (
    DISCOVER_VENDOR_LIMIT,
    DISCOVER_VENDOR_SHARE,
    HOST_BLOCK_THRESHOLD,
    VERIFY_VENDOR_SHARE,
    client_for_run,
    discover_host_cap,
)
from ultron.storage import ledger, runs

# Seed groups, in query order. ``other`` = profile-linked auto seeds that are neither agent nor feed seeds
# (manual, imported). Pack seeds outside the profile's sectors or regions are never queried.
GROUPS = ("agent", "hint", "pack", "related", "other", "feed")
FEED_SOURCE_TYPES = {"feed_discovered", "feed_company"}
NON_FEED_RESERVE = 0.5
# Share of seed slots kept for seeds without enough history, so new boards still get explored (at least 1 when capped).
EXPLORATION_RESERVE = 0.1
# Share of seed slots (rounded down) kept for the tail groups (``other``, ``feed``) when the plain order gives them no
# slot. Campaigns C24 and C26 filled all 400 slots before both groups, so Kimchi's guessed board, stored from a feed
# posting that fit the profile, was never queried and its two valid roles were missed (issue #213). Only tail seeds
# without a measured zero-keep history take it, so it rotates through the tail as boards get measured.
TAIL_GROUPS = ("other", "feed")
TAIL_RESERVE = 0.04
# Seeds this run requested (failures included, budget skips excluded); finalize turns them into yield rows.
SEED_ATTEMPTS_FILE = "seed_attempts.jsonl"
# Per queried board: postings the vendor listed, those that matched the profile, and those the per-board cap cut.
BOARD_REPORT_FILE = "board_report.jsonl"
# MARK III ``seed_request_host``: the host group protected by ``max_requests_per_host``.
_VENDOR_HOSTS = {
    "greenhouse": "boards.greenhouse.io",
    "lever": "jobs.lever.co",
    "workable": "apply.workable.com",
    "occupop": "api.occupop.com",
    "candidatemanager": "www.candidatemanager.net",
}


def seed_request_host(seed) -> str:
    """Return the host against which this board uses request capacity."""
    vendor = str(seed.ats or "").strip().lower()
    if vendor == "ashby":
        return ASHBY_API_HOST
    board = str(seed.board_identifier or "").strip()
    if vendor == "hirehive":  # every board is its own tenant host (<board>.hirehive.com)
        return f"{board.casefold()}.hirehive.com"
    if "://" in board or "/" in board or "." in board:
        parsed = urlparse(board if "://" in board else f"//{board}")
        if parsed.hostname:
            return parsed.hostname.casefold().rstrip(".")
    return _VENDOR_HOSTS.get(vendor, vendor or "unknown")


@dataclass(frozen=True, slots=True)
class SeedYield:
    """A seed's history for one profile: finalized runs that queried it, and runs that kept a posting from it."""

    attempts: int = 0
    keeps: int = 0

    @property
    def measured(self) -> bool:
        """Return True when a seed has been tried in at least three runs."""
        return self.attempts >= 3

    @property
    def deprioritized(self) -> bool:
        """Return True when a seed yielded zero keeps across five or more runs."""
        return self.attempts >= 5 and self.keeps == 0

    def rank(self) -> tuple[int, float]:
        """Seeds with keeps by keep ratio, then unmeasured seeds, then measured seeds without keeps."""
        if self.keeps > 0:  # even before 3 attempts: a seed that already produced keeps beats an unused one
            return 0, -self.keeps / self.attempts
        if not self.measured:
            return 1, 0.0
        return 2, 0.0


def seed_key(seed) -> str:
    """Return the canonical ``<vendor>:<identifier>`` key for a board seed."""
    return ":".join(seed_identity(seed.ats, seed.board_identifier))


def load_seed_yields(profile_slug: str) -> dict[str, tuple[int, int]]:
    """The profile's seed history from the ledger; empty (and no ledger created) before the first finalize."""
    if not (home.ultron_home() / "ultron.sqlite3").exists():
        return {}
    try:
        with closing(ledger.connect()) as conn:
            return ledger.seed_yields(conn, profile_slug)
    except sqlite3.Error:
        return {}


# Pack seed scopes beyond the legacy ``EU``, and the words of a profile's preferred regions or eligibility terms
# that select them. A scoped pack never competes for the seed slots of a profile in another region.
SCOPE_REGION_TERMS: dict[str, tuple[str, ...]] = {
    "LATAM": (
        "latam", "latin america", "latinoamerica", "south america", "central america", "americas", "brazil", "brasil",
        "mexico", "argentina", "colombia", "chile", "peru", "uruguay", "paraguay", "bolivia", "ecuador", "venezuela",
        "costa rica", "panama", "guatemala", "honduras", "el salvador", "nicaragua", "dominican republic",
        "puerto rico", "sao paulo", "rio de janeiro", "buenos aires", "bogota", "medellin", "cali", "mexico city",
        "ciudad de mexico", "cdmx", "guadalajara", "monterrey", "puebla", "queretaro", "tijuana", "lima",
        "montevideo", "quito", "curitiba", "belo horizonte", "porto alegre", "recife", "brasilia", "fortaleza",
        "florianopolis", "rosario", "mendoza", "barranquilla", "valparaiso", "asuncion", "santo domingo",
        "san salvador", "tegucigalpa", "managua", "guatemala city",
    ),
    "IE": (
        "ireland", "irish", "dublin", "cork", "galway", "limerick", "waterford", "kilkenny", "sligo", "drogheda",
        "dundalk", "athlone", "navan", "ennis", "tralee", "letterkenny", "wexford", "carlow", "kildare", "wicklow",
        "meath", "westmeath", "louth", "kerry", "mayo", "donegal", "tipperary", "cavan", "monaghan", "offaly",
        "laois", "roscommon", "leitrim", "longford",
    ),
    # States and major cities. Left out on purpose: "Georgia" (also a country), a bare "Washington" (only
    # "Washington DC"/"Washington State"), and cities that share their name with a city elsewhere ("San José",
    # "Portland", "Columbus", "Panama City").
    "US": (
        "united states", "usa", "us", "u.s.", "north america",
        "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
        "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
        "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
        "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
        "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
        "utah", "vermont", "virginia", "west virginia", "wisconsin", "wyoming", "washington dc", "washington d.c.",
        "washington state", "district of columbia",
        "new york city", "los angeles", "chicago", "houston", "phoenix", "philadelphia", "san antonio",
        "san diego", "dallas", "austin", "san francisco", "seattle", "boston", "atlanta", "miami", "denver",
        "nashville", "detroit", "minneapolis", "baltimore", "pittsburgh", "orlando", "tampa", "las vegas",
        "salt lake city", "kansas city", "st. louis", "saint louis", "raleigh", "sacramento", "indianapolis",
        "jacksonville", "memphis", "milwaukee", "oklahoma city", "albuquerque", "tucson", "honolulu",
        "new orleans", "charlotte nc",
    ),
}
# Phrases removed from the profile text before matching a scope: "New Mexico" is a US state, not Mexico.
SCOPE_EXCLUDED_PHRASES: dict[str, tuple[str, ...]] = {"LATAM": ("new mexico",)}
# US state codes after a comma ("Austin, TX"), only those that are not also ISO country codes ("IN" is India,
# "CA" Canada, "DE" Germany), so "Bangalore, IN" never reads as Indiana.
_US_STATE_CODE = re.compile(
    r",\s*(?:AK|CT|FL|HI|IA|KS|MI|NH|NJ|NM|NY|ND|OH|OK|OR|RI|TX|UT|VT|WA|WV|WI|WY|DC)\b"
)
# Scopes that fit every profile.
GLOBAL_SCOPES = frozenset({"GLOBAL", "WORLDWIDE"})
# ``_rank`` order of a pack seed that does not fit the profile (another sector or another region): it is left
# out of the selection entirely, never queried as filler. A profile without a matching pack relies on the seeds
# the agent generates for it (``ultron seeds plan``).
EXCLUDED_RANK = 6
# ``_rank`` order of a board stored for another region that shares a sector with a profile that states it wants
# remote-only work: a pack board, or a related profile's board (its sectors are those of the profiles that verified
# it). A stored scope is where the pack or profile that found the board searches, not where a remote employer
# hires: Coinbase and Twilio were stored as LATAM and never offered to a US remote profile (issue #172, owner
# decision 2026-12-05). Such a board is queried only with the capacity left after every other group, and does not
# count toward a cold start. A profile that accepts on-site work, and a board of another sector, still never get
# it (session 2: US hospital boards, and EU technology boards, filled an Irish nursing profile's slots).
WIDE_SCOPE_RANK = 5


def _profile_region_text(profile: dict | None) -> str:
    scope = location_scope(profile)
    return " | ".join((*scope["preferred"], *scope["eligibility_terms"]))


def seed_scope_fits(scope: str, profile: dict | None, *, geo: GeoScope | None = None,
                    region_text: str | None = None) -> bool:
    """Whether a pack seed's ``country_scope`` fits the profile's regions.

    ``EU`` (also a missing scope) fits European and region-free profiles, as before. ``GLOBAL`` fits every
    profile. A scope from ``SCOPE_REGION_TERMS`` fits a region-free profile, or one whose preferred regions or
    eligibility terms name it (a country, a city or the region itself). Any other scope fits every profile.
    """
    scope = str(scope or "").strip().upper() or "EU"
    geo = geo or geo_scope(profile)
    if scope == "EU":
        return geo != "other"
    if scope in GLOBAL_SCOPES or geo == "global":
        return True
    terms = SCOPE_REGION_TERMS.get(scope)
    if terms is None:
        return True
    text = _profile_region_text(profile) if region_text is None else region_text
    if scope == "US" and _US_STATE_CODE.search(text):
        return True
    for phrase in SCOPE_EXCLUDED_PHRASES.get(scope, ()):
        text = re.sub(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", " ", normalize_text(text))
    return any(contains_term(text, term) for term in terms)


def profile_seed_scope(profile: dict | None) -> str:
    """The ``country_scope`` a board newly verified for ``profile`` is stored with.

    ``EU`` for a European profile (as before), the first ``SCOPE_REGION_TERMS`` region the profile names (a
    Colombian profile gives ``LATAM``), and ``GLOBAL`` otherwise, so ``seed_scope_fits`` offers the board to
    related profiles of the same region instead of to European ones.
    """
    geo = geo_scope(profile)
    if geo == "eu":
        return "EU"
    if geo == "other":
        text = _profile_region_text(profile)
        for scope in SCOPE_REGION_TERMS:
            if seed_scope_fits(scope, profile, geo=geo, region_text=text):
                return scope
    return "GLOBAL"


def _rank(seed, profile_slug: str, sectors: set[str], geo: GeoScope = "eu", region_text: str = "",
          related: frozenset[str] = frozenset(),
          related_sectors: Mapping[str, frozenset[str]] | None = None, wide_scope: bool = False) -> tuple[int, str]:
    """``(order, group)``: agent and hint → pack matching sectors & region → related → other auto → feed.

    A ``hint`` seed is a board verified from a feed company whose fitting posting it lists (``feed_hint``).

    A pack seed fits when the profile declares no sector or the seed has none, or they share one (free-text
    profile sectors outside the vocabulary share none), and when its ``country_scope`` fits the profile. A related
    seed (a board verified for another profile of the same role family, see ``related_profile_slugs``) fits when
    its ``country_scope`` fits; its feed boards rank as ``feed``. A pack or related seed stored for another region
    ranks last (``WIDE_SCOPE_RANK``) when ``wide_scope`` (the profile states it wants remote-only work) and it shares
    a sector with the profile; ``related_sectors`` maps each related profile to its sectors. Other seeds that do not
    fit are excluded.
    """
    scope = str(getattr(seed, "country_scope", "") or "").strip().upper()
    if profile_slug in seed.profiles:
        if seed.source_type == "agent_generated":
            return 0, "agent"
        if seed.source_type == FEED_HINT_SOURCE_TYPE:
            return 0, "hint"
        if seed.source_type in FEED_SOURCE_TYPES:
            return 4, "feed"
        return 3, "other"
    group = "feed" if seed.source_type in FEED_SOURCE_TYPES else "related"
    if related.intersection(seed.profiles):
        if not seed_scope_fits(scope, None, geo=geo, region_text=region_text):
            owners = {s for slug in seed.profiles for s in (related_sectors or {}).get(slug, ())}
            shares = wide_scope and sectors.intersection({*(seed.sectors or ()), *owners})
            return (WIDE_SCOPE_RANK, group) if shares else (EXCLUDED_RANK, "excluded")
        # A related profile's feed boards stay feed boards, so the non-feed reserve still protects curated ones.
        return (4, "feed") if group == "feed" else (2, "related")
    shared_sector = bool(sectors.intersection(seed.sectors or ()))
    sector_match = not sectors or not seed.sectors or shared_sector
    if sector_match and seed_scope_fits(scope, None, geo=geo, region_text=region_text):
        return 1, "pack"
    return (WIDE_SCOPE_RANK, "pack") if wide_scope and shared_sector else (EXCLUDED_RANK, "excluded")


# Fewer seeds than this that fit the profile make a run a cold start: the skill then proposes more companies
# and runs more ATS ``site:`` searches (MARK II cold-start mode).
COLD_START_SEEDS = 15


def _defer_paused(client, vendor: str, seed, deferred: set[str]) -> bool:
    """Whether to retry ``seed`` after the other boards: its vendor is paused (not blocked) and it was not deferred."""
    budget = client.vendor_budget
    if budget is None or vendor in budget.blocked or vendor not in budget.paused_until or seed.seed_id in deferred:
        return False
    deferred.add(seed.seed_id)
    return True


# A deferred board waits out at most this much of its vendor's pause before its one retry (campaign C25: Workable's
# second pause, 260 s, was still running when its 25 deferred boards came back, so all were skipped unqueried).
MAX_PAUSE_WAIT_SECONDS = 300.0


def wait_out_pause(client, vendor: str, seed, deferred: set[str]) -> None:
    """Before the retry of a deferred board, sleep through what is left of its vendor's pause when that is short."""
    budget = client.vendor_budget
    if budget is None or seed.seed_id not in deferred:
        return
    remaining = budget.pause_remaining(vendor)
    allowance = client.vendor_allowance(vendor)
    # No request can follow the pause when the vendor's allowance or the client's global budget is spent: no wait
    # (Codex review of #211).
    spent = client.requests_made >= client.max_requests or (allowance is not None and allowance <= 0)
    if remaining and remaining <= MAX_PAUSE_WAIT_SECONDS and not spent:
        client.wait(remaining)


def related_profile_sectors(profile_slug: str, profile: dict | None) -> dict[str, frozenset[str]]:
    """Saved profiles of the same role family, whose seeds this one reuses, mapped to their sectors.

    Related means the same label, a shared vocabulary pack, or a shared distinctive role word
    (``related_profiles_by_role_word``). Saved profiles are read once. Companies verified for one of them hire for
    this profile's roles too, so ``discover ats`` queries their boards after the packs instead of waiting for this
    profile's own seed rounds to rediscover them.
    """
    if not profile:
        return {}
    saved = load_saved_profiles()
    families = {slug: role_family(other) for slug, other in saved.items()}
    slugs = (*related_profiles(profile_slug, role_family(profile), families),
             *related_profiles_by_role_word(profile_slug, profile, saved))
    return {slug: frozenset(profile_sector_values((saved[slug].get("criteria") or {}).get("sectors")))
            for slug in slugs if slug in saved}


def related_profile_slugs(profile_slug: str, profile: dict | None) -> frozenset[str]:
    """The slugs of ``related_profile_sectors``."""
    return frozenset(related_profile_sectors(profile_slug, profile))


def eligible_seed_count(profile_slug: str, profile: dict) -> int:
    """Inventory seeds that fit the profile: its linked auto seeds, packs matching its sectors and region, and
    seeds of related profiles whose scope fits. Boards stored for another region (``WIDE_SCOPE_RANK``) do not count:
    they only fill leftover capacity, so they must not hide a cold start."""
    sectors = profile_sector_values((profile.get("criteria") or {}).get("sectors"))
    geo = geo_scope(profile)
    region_text = _profile_region_text(profile)
    related = related_profile_slugs(profile_slug, profile)
    rows = best_ranked_rows(profile_slug, related, lambda seed: _rank(seed, profile_slug, sectors, geo, region_text,
                                                                      related))
    return sum(1 for _seed, order, _group in rows if order < WIDE_SCOPE_RANK)


def best_ranked_rows(profile_slug: str, related, rank, exclude=frozenset()) -> list[tuple]:
    """``(seed, order, group)`` for each inventory board, from its best-ranked row (the first on a tie).

    A board can have several rows, such as its pack row and a related profile's verified row. In campaign C22
    Canonical's pack row, stored for Latin America, hid the row a related profile verified for Europe, so the
    junior Madrid profile never queried the board. Boards in ``exclude`` (``seed_key`` values) are left out.
    """
    best: dict[str, tuple] = {}
    for seed in inventory_rows(profile_slug, related):
        key = seed_key(seed)
        if key in exclude:
            continue
        item = (seed, *rank(seed))
        if key not in best or item[1] < best[key][1]:
            best[key] = item
    return list(best.values())


def profile_seeds(profile_slug: str, profile: dict, limit: int, per_host: int, *,
                  exclude: set[str] | None = None, occupied_hosts: dict[str, int] | None = None) -> list:
    """Up to ``limit`` inventory boards that fit the profile's sectors and region, as ``discover ats`` picks them."""
    criteria = profile.get("criteria") or {}
    seeds, _groups, _stats = _select_seeds(profile_slug, criteria.get("sectors"), limit, per_host,
                                           geo=geo_scope(profile), yields=load_seed_yields(profile_slug),
                                           profile=profile, exclude=exclude, occupied_hosts=occupied_hosts)
    return [seed for seed, _group in seeds]


def _select_seeds(
    profile_slug: str, profile_sectors, limit: int, per_host: int, *, geo: GeoScope = "eu",
    yields: dict[str, tuple[int, int]] | None = None, profile: dict | None = None,
    exclude: set[str] | None = None, occupied_hosts: dict[str, int] | None = None, wide_scope: bool = True,
    tail_reserve: bool = True,
) -> tuple[list[tuple[object, str]], dict[str, dict[str, int]], dict[str, int]]:
    """Curated seeds first, then ``limit`` with a non-feed reserve, then the MARK III per-host cap.

    Seeds whose history for this profile (``yields``: seed key -> ``(attempts, keeps)``) shows 5+ attempts
    without a kept posting go last, after every group. Within a group, seeds with keeps come first by keep
    ratio, then seeds with fewer than 3 attempts, then measured seeds without keeps; ties keep the
    zero-postings flag and ``priority`` order (stable). With no history this is the plain group/priority order.
    When eligible seeds exceed ``limit``, ``EXPLORATION_RESERVE`` of it (at least 1) is kept for unmeasured
    seeds: when the plain order would leave them out, the best-ranked ones are picked first (taking host and
    feed slots before the rest). When the plain order leaves a ``TAIL_GROUPS`` group without a slot,
    ``TAIL_RESERVE`` of ``limit`` (rounded down) goes the same way to its seeds that are not measured without keeps
    (``tail_reserve=False`` turns it off). Feed seeds may take at most ``limit`` minus the reserved share
    (``NON_FEED_RESERVE`` of ``limit``, or fewer when fewer non-feed seeds fit under the host cap). Host slots
    are counted only for seeds actually selected, so a seed dropped by the feed cap leaves its host slot to a
    later seed, and a host-capped seed does not use a seed slot. Boards stored for another region
    (``WIDE_SCOPE_RANK``) are picked in a second pass with only the seed and host capacity the fitting boards
    left; ``wide_scope=False`` leaves them out (seed-round coverage counts fitting boards only). Returns the
    selected ``(seed, group)`` pairs in query order, per-group counts (``host_capped``, ``capped``) and yield
    stats (``deprioritized``, ``exploration_reserved``, ``tail_reserved``).
    """
    sectors = profile_sector_values(profile_sectors)
    region_text = _profile_region_text(profile)
    history = yields or {}

    def stat(seed) -> SeedYield:
        attempts, keeps = history.get(seed_key(seed), (0, 0))
        return SeedYield(max(0, int(attempts)), max(0, int(keeps or 0)))

    excluded = exclude or set()
    related_sectors = related_profile_sectors(profile_slug, profile)
    related = frozenset(related_sectors)
    remote_only = wide_scope and states_remote_only((profile or {}).get("criteria"))
    best = best_ranked_rows(
        profile_slug, related,
        lambda seed: _rank(seed, profile_slug, sectors, geo, region_text, related, related_sectors, remote_only),
        excluded,
    )
    ranked = sorted(
        (item for item in best if item[1] < EXCLUDED_RANK),
        key=lambda item: (
            stat(item[0]).deprioritized,
            item[1],
            *stat(item[0]).rank(),
            1 if (item[0].verification or {}).get("postings") == 0 else 0,
            item[0].priority,
        ),
    )
    counts = {g: {"queried": 0, "failed": 0, "skipped": 0, "host_capped": 0, "capped": 0} for g in GROUPS}
    hosts = dict(occupied_hosts or {})
    fitting = [item for item in ranked if item[1] < WIDE_SCOPE_RANK]
    selected, reserved, tail_reserved = _pick(fitting, limit, max(1, per_host), hosts, stat, counts,
                                              tail_reserve=tail_reserve)
    wide = [item for item in ranked if item[1] == WIDE_SCOPE_RANK]
    if wide:
        for seed, _group in selected:
            host = seed_request_host(seed)
            hosts[host] = hosts.get(host, 0) + 1
        more, more_reserved, _tail = _pick(wide, limit - len(selected), max(1, per_host), hosts, stat, counts,
                                           tail_reserve=False)
        selected, reserved = [*selected, *more], reserved + more_reserved
    stats = {
        "deprioritized": sum(1 for seed, _order, _group in ranked if stat(seed).deprioritized),
        "exploration_reserved": reserved,
        "tail_reserved": tail_reserved,
    }
    return selected, counts, stats


def _tail_reserve(ranked: list, plain: set[int], limit: int, stat) -> tuple[list[int], int]:
    """``(candidates, slots)`` of the tail reserve: the groups of ``TAIL_GROUPS`` the plain order left without a slot.

    Candidates are their seeds that are not measured without keeps, alternating between the starved groups in ranked
    order, so one group cannot take every reserved slot.
    """
    if len(ranked) <= limit:
        return [], 0
    served = {ranked[i][2] for i in plain}
    queues = [
        [i for i, (seed, _order, group) in enumerate(ranked) if group == tail and stat(seed).rank()[0] < 2]
        for tail in TAIL_GROUPS if tail not in served
    ]
    candidates = [i for row in zip_longest(*queues) for i in row if i is not None]
    return candidates, min(int(limit * TAIL_RESERVE), len(candidates))


def _pick(ranked: list, limit: int, per_host: int, occupied_hosts: dict[str, int], stat,
          counts: dict[str, dict[str, int]], *,
          tail_reserve: bool = True) -> tuple[list[tuple[object, str]], int, int]:
    """One selection pass of ``_select_seeds`` over ``ranked``; adds capped counts.

    Returns the picked pairs, the seeds only the exploration reserve brought in, and those only the tail reserve did.
    """
    # Non-feed seeds that would fit under the host cap on their own: the size of the reserve.
    hosts = dict(occupied_hosts)
    non_feed = 0
    for seed, _order, group in ranked:
        host = seed_request_host(seed)
        if group != "feed" and hosts.get(host, 0) < per_host:
            hosts[host] = hosts.get(host, 0) + 1
            non_feed += 1
    feed_cap = limit - min(non_feed, ceil(limit * NON_FEED_RESERVE))
    unmeasured = [i for i, (seed, _order, _group) in enumerate(ranked) if not stat(seed).measured]
    reserve = min(max(1, ceil(limit * EXPLORATION_RESERVE)), len(unmeasured)) if len(ranked) > limit else 0

    def fill(*quotas: tuple[list[int], int]) -> tuple[list[int], dict[int, str]]:
        """Pick up to ``wanted`` of each ``(explore, wanted)`` quota first, then fill the rest in ranked order."""
        hosts = dict(occupied_hosts)
        chosen: list[int] = []
        reason: dict[int, str] = {}
        feeds = 0

        def consider(i: int) -> bool:
            nonlocal feeds
            seed, _order, group = ranked[i]
            host = seed_request_host(seed)
            if hosts.get(host, 0) >= per_host:
                reason[i] = "host_capped"
                return False
            if len(chosen) >= limit or (group == "feed" and feeds >= feed_cap):
                reason[i] = "capped"
                return False
            hosts[host] = hosts.get(host, 0) + 1
            feeds += group == "feed"
            chosen.append(i)
            reason.pop(i, None)
            return True

        for explore, wanted in quotas:
            picked = 0
            for i in explore:
                if picked >= wanted:
                    break
                picked += i not in chosen and consider(i)
        taken = set(chosen)
        for i in range(len(ranked)):
            if i not in taken:
                consider(i)
        return chosen, reason

    chosen, reason = fill()
    plain = set(chosen)
    # Exploration reserve: when the plain order gives unmeasured seeds fewer slots than the reserve, pick the
    # best-ranked unmeasured seeds first (they take host and feed slots before the rest), then refill. The tail
    # reserve then keeps its slots for the starved tail groups the same way.
    quotas = []
    if reserve > len(plain.intersection(unmeasured)):
        quotas.append((unmeasured, reserve))
    tail, tail_slots = _tail_reserve(ranked, plain, limit, stat) if tail_reserve else ([], 0)
    if tail_slots:
        quotas.append((tail, tail_slots))
    if quotas:
        chosen, reason = fill(*quotas)
    reserved = len(set(chosen).intersection(unmeasured) - plain - set(tail))
    tail_reserved = len(set(chosen).intersection(tail) - plain)
    for i, why in reason.items():
        counts[ranked[i][2]][why] += 1
    # Query in pick order: reserved exploration seeds first, so a higher-ranked board on the same host cannot
    # spend the shared host request budget before them; without a reserve this is the ranked order.
    return [(ranked[i][0], ranked[i][2]) for i in chosen], reserved, tail_reserved


def clean_posting(posting):
    """``posting`` with its title and location cleaned of markup and stray whitespace."""
    return replace(posting, title=clean_text(posting.title), location=clean_text(posting.location))


def posting_candidate(seed, posting, *, search_pass: str = "",
                      unverified_employer: bool | None = None) -> CandidateUrl | None:
    """The candidate row of a board posting (``None`` without an apply URL); ``search_pass`` tags its origin.

    ``unverified_employer`` is the board's ownership verdict (``is_unconfirmed_board``); when ``None`` it is read
    from ``seed``'s own row alone.
    """
    url = str(posting.apply_url or "").strip()
    if not url:
        return None
    normalized = normalize_url(url)
    source_key = f"{seed.ats}:{seed.board_identifier}"
    snippet = " | ".join(part for part in (posting.location, posting.remote_hint) if part).strip()
    return CandidateUrl(
        query_id=source_key,
        query="",
        source_url=url,
        normalized_url=normalized,
        domain=domain_of(normalized),
        ats_title=posting.title,
        ats_location=posting.location,
        ats_remote_hint=posting.remote_hint,
        ats_company=clean_text(seed.company),
        source_type="ats_api",
        source_key=source_key,
        source_label=f"{seed.company} ({seed.ats})",
        unverified_employer=seed_store.is_unconfirmed(seed) if unverified_employer is None else unverified_employer,
        hit_title=posting.title,
        snippet=snippet,
        matched_vendor=seed.ats,
        search_pass=search_pass,
        provider_job_key=posting.provider_job_key,
        **board_listing_fields(seed.ats, posting),
    )


# Every search proposal that did not become a verified seed, with its reason (campaign C21: Iris.ai's
# proposal left no trace). A separate file: ``seeds verify`` rewrites ``seeds_unresolved.jsonl``.
SEARCH_UNRESOLVED_FILE = "search_proposals_unresolved.jsonl"


def _verify_search_proposals(
    run: dict, out_dir, *, timeout: int
) -> tuple[int, int, dict[str, list], dict[str, int], dict[str, int]]:
    """Verify new ATS boards from ``seed_proposals_from_search.jsonl``, save them, and cache their postings.

    The last two items are the verification client's requests per host and per vendor. Proposals that were not
    verified, including those left untried by the per-run limit or an exhausted budget, are written to
    ``SEARCH_UNRESOLVED_FILE``.
    """
    rows = runs.read_jsonl(out_dir / seed_store.SEARCH_PROPOSALS_FILE)
    if not rows:
        return 0, 0, {}, {}, {}
    verify_client = client_for_run(run, block_threshold=HOST_BLOCK_THRESHOLD, vendor_share=VERIFY_VENDOR_SHARE)
    known = {seed_identity(s.ats, s.board_identifier) for s in load_inventory(run["profile_slug"])}
    limit = run["settings"]["new_companies_per_run"]
    verified = []
    prefetched: dict[str, list] = {}
    unconfirmed_seeds = []
    tried = 0
    page_hops = seed_store.PageHops()
    unresolved: list[dict] = []
    stop = ""
    for row in rows:
        if not isinstance(row, dict):
            continue
        ats = str(row.get("ats") or "").strip().lower()
        board = str(row.get("board") or "").strip()
        if ats and board and seed_identity(ats, board) in known:
            continue
        stop = stop or ("not_tried_limit" if tried >= limit else "")
        if stop:
            unresolved.append({"company": row.get("company"), "reason": stop, "proposal": row})
            continue
        tried += 1
        result = seed_store.verify_proposal(
            seed_store.proposal_from_row(row),
            client=verify_client, timeout=timeout, verify_only=True, page_hops=page_hops,
        )
        if result.status == "verified" and result.seed:
            known.add(seed_identity(result.seed.ats, result.seed.board_identifier))
            verified.append(result.seed)
            # Workday verification only samples two pages. Query the board with the
            # discovery budget and location preferences, just like an existing seed.
            if result.seed.ats != "workday":
                prefetched[result.seed.seed_id] = [clean_posting(p) for p in result.jobs]
            continue
        unresolved.append({"company": result.proposal.company, "reason": result.reason, "proposal": row})
        if (unconfirmed := seed_store.stored_seed(result)) is not None:
            # A guessed board not proven to be the proposal's: stored tagged at low priority (seed_yield decides).
            known.add(seed_identity(unconfirmed.ats, unconfirmed.board_identifier))
            unconfirmed_seeds.append(unconfirmed)
        if result.reason == "budget_exhausted":
            stop = "not_tried_budget"
    runs.write_jsonl(out_dir / SEARCH_UNRESOLVED_FILE, unresolved)
    added = 0
    if verified or unconfirmed_seeds:
        try:
            added = seed_store.add_seeds([*verified, *unconfirmed_seeds], profile_slug=run["profile_slug"],
                                         country_scope=profile_seed_scope(run.get("profile_snapshot")))
        except seed_store.SeedFileError:
            added = 0
    return len(verified), added, prefetched, verify_client.requests_by_host(), verify_client.requests_by_vendor()


def _merge_counts(*counts: dict[str, int]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for count in counts:
        for key, value in count.items():
            merged[key] = merged.get(key, 0) + value
    return dict(sorted(merged.items()))


def discover_ats(run_id: str) -> dict:
    """Query ATS board APIs for active profile seeds and record candidate URLs."""
    run = runs.load_run(run_id)
    settings = run["settings"]
    out_dir = runs.run_dir(run_id)
    profile = run.get("profile_snapshot") or {}
    criteria = profile.get("criteria") or {}
    pack = active_pack(profile)
    geo = geo_scope(profile)
    scope = location_scope(profile)
    remote_required = is_remote_required(criteria)
    title_vocabulary = build_title_vocabulary(criteria, vocabulary=pack)
    per_seed = settings["ats_api_max_jobs_per_seed"]
    timeout = settings["ats_api_timeout"]
    search_verified, search_added, prefetched, verify_requests, verify_vendor_requests = _verify_search_proposals(
        run, out_dir, timeout=timeout,
    )
    per_host = discover_host_cap(settings)
    client = client_for_run(run, block_threshold=HOST_BLOCK_THRESHOLD, vendor_share=DISCOVER_VENDOR_SHARE,
                            vendor_limit=DISCOVER_VENDOR_LIMIT, max_requests_per_host=per_host)
    seeds, groups, yield_stats = _select_seeds(
        run["profile_slug"], criteria.get("sectors"),
        settings["max_seeds_per_run"], per_host, geo=geo,
        yields=load_seed_yields(run["profile_slug"]), profile=profile,
    )
    retired_seeds = load_inventory(
        run["profile_slug"], related_profile_slugs(run["profile_slug"], profile), retired=True,
    )
    board_report = [
        {"seed_key": seed_key(seed), "company": seed.company, "group": "retired",
         "listed": 0, "matched": 0, "cut": 0, "skipped": True, "reason": "vendor_disabled"}
        for seed in retired_seeds
    ]

    candidates: list[CandidateUrl] = []
    seen_urls: set[str] = set()
    errors: list[dict] = []
    claims = confirmed_board_claims(inventory_rows(None))
    queried = 0
    budget_spent = False
    # Workday boards paginate: each one gets an equal share of what the vendor budget leaves for this stage.
    workday_left = sum(1 for seed, _group in seeds if seed.ats == "workday" and seed.seed_id not in prefetched)

    # Boards of a vendor whose breaker only paused it are retried once, after the other boards.
    queue = deque(seeds)
    deferred: set[str] = set()
    recovery = BoardRecovery(run["profile_slug"], profile_seed_scope(profile))
    known_seed_ids = {seed.seed_id for seed, _group in seeds}
    while queue or (recovery.pending and not budget_spent):
        if not queue:
            alternative = recovery.resolve(client, timeout, known_seed_ids)
            if alternative is None:
                continue
            recovered_seed, group, jobs = alternative
            known_seed_ids.add(recovered_seed.seed_id)
            prefetched[recovered_seed.seed_id] = [clean_posting(job) for job in jobs]
            seeds.append((recovered_seed, group))
            queue.append((recovered_seed, group))
        seed, _group = queue.popleft()
        if seed.seed_id in prefetched:
            queried += 1
            postings = prefetched[seed.seed_id]
        else:
            if budget_spent:
                errors.append({"seed_id": seed.seed_id, "error": "request_budget_exhausted", "skipped": True})
                continue
            wait_out_pause(client, seed.ats, seed, deferred)
            queried += 1
            try:
                options = {}
                if seed.ats == "workday":
                    options["preferred_locations"] = scope["preferred"]
                    allowance = client.vendor_allowance("workday")
                    if allowance is not None:
                        options["max_pages"] = max(1, allowance // max(1, workday_left))
                    workday_left -= 1
                elif seed.ats == "greenhouse":
                    options["include_content"] = True  # fetch then builds Greenhouse-hosted postings with no request
                postings = [clean_posting(p) for p in fetch_vendor_jobs(
                    seed.ats, seed.board_identifier, client=client, timeout=timeout, **options)]
            except RequestBudgetExceeded as exc:
                if exc.scope == "host":
                    errors.append({
                        "seed_id": seed.seed_id, "error": "host_budget_exhausted", "host": exc.host, "skipped": True,
                    })
                elif exc.scope == "vendor":
                    errors.append({
                        "seed_id": seed.seed_id, "error": "vendor_budget_exhausted", "vendor": exc.vendor,
                        "skipped": True,
                    })
                else:
                    budget_spent = True
                    errors.append({"seed_id": seed.seed_id, "error": "request_budget_exhausted", "skipped": True})
                continue
            except AtsClientError as exc:
                errors.append({"seed_id": seed.seed_id, "error": str(exc)})
                continue
            except VendorBlocked as exc:
                if _defer_paused(client, exc.vendor, seed, deferred):
                    queried -= 1
                    workday_left += seed.ats == "workday"  # its share of the Workday pages waits for the retry
                    queue.append((seed, _group))
                    continue
                # Hosts of this vendor (any tenant) answered 429/403 too often in this run: no request was sent.
                errors.append({"seed_id": seed.seed_id, "error": "vendor_blocked", "vendor": exc.vendor,
                               "host": exc.host, "skipped": True})
                if exc.vendor in client.vendors_blocked():
                    recovery.offer(seed, _group)
                continue
            except HostBlocked as exc:
                # The host kept answering 429/403: no request was sent for this board.
                errors.append({"seed_id": seed.seed_id, "error": "host_blocked", "host": str(exc).split(": ", 1)[-1],
                               "skipped": True})
                recovery.offer(seed, _group)
                continue
            except HttpError as exc:
                # The rate-limited answer that started a vendor pause: this board is retried after the others too.
                if exc.status_code == 429 and _defer_paused(client, seed.ats, seed, deferred):
                    queried -= 1
                    workday_left += seed.ats == "workday"
                    queue.append((seed, _group))
                    continue
                if exc.status_code == 404 or seed.ats in client.vendors_blocked():
                    recovery.offer(seed, _group)
                errors.append({"seed_id": seed.seed_id, "error": f"http_error: {exc} (status={exc.status_code})"})
                continue
            except URLRejected as exc:
                errors.append({"seed_id": seed.seed_id, "error": f"url_rejected: {exc}"})
                continue
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                errors.append({"seed_id": seed.seed_id, "error": f"unexpected_payload: {exc!r}"})
                continue
        kept = [
            p for p in postings
            if passes_coarse_prefilter(p, title_vocabulary=title_vocabulary, vocabulary=pack)
            and not is_clearly_ineligible_at_discovery(
                p, geo=geo, remote_required=remote_required, excluded_location_terms=scope["excluded_terms"],
            )
        ]
        kept.sort(
            key=lambda p: posting_rank_score(
                p,
                title_vocabulary=title_vocabulary,
                vocabulary=pack,
                geo=geo,
                remote_required=remote_required,
                preferred_regions=scope["preferred"],
                eligibility_terms=scope["eligibility_terms"],
                excluded_location_terms=scope["excluded_terms"],
            ),
            reverse=True,
        )
        board_report.append({"seed_key": seed_key(seed), "company": seed.company, "group": _group,
                             "listed": len(postings), "matched": len(kept), "cut": max(0, len(kept) - per_seed)})
        for posting in kept[:per_seed]:
            candidate = posting_candidate(seed, posting, unverified_employer=is_unconfirmed_board(seed, claims))
            if candidate is None or candidate.normalized_url in seen_urls:
                continue
            seen_urls.add(candidate.normalized_url)
            candidates.append(candidate)

    # Keep candidates added by other stages (web search, feeds); ATS rows are rebuilt on every run.
    # A feed row for a posting this run also found through its ATS board yields to the ATS row.
    previous = runs.read_jsonl(out_dir / "candidates.jsonl")
    ats_identities = {_identity(c.model_dump()) for c in candidates}
    kept_rows = [
        r for r in previous
        if r.get("source_type") != "ats_api"
        and not (str(r.get("source_type") or "").startswith("feed:") and _identity(r) in ats_identities)
    ]
    merged = [*candidates, *kept_rows]
    runs.write_jsonl(out_dir / "candidates.jsonl", merged)
    runs.write_jsonl(out_dir / "seed_errors.jsonl", errors)
    runs.write_jsonl(out_dir / BOARD_REPORT_FILE, board_report)
    skipped_ids = {e["seed_id"] for e in errors if e.get("skipped")}
    runs.write_jsonl(
        out_dir / SEED_ATTEMPTS_FILE,
        [{"seed_key": seed_key(seed)} for seed, _group in seeds if seed.seed_id not in skipped_ids],
    )
    runs.mark_stage(run_id, "discover_ats")
    skipped = sum(1 for e in errors if e.get("skipped"))
    # Per group: queried = selected and requested (failures included); skipped = selected but not requested.
    group_of = {seed.seed_id: group for seed, group in seeds}
    for _seed, group in seeds:
        groups[group]["queried"] += 1
    for error in errors:
        group = groups[group_of[error["seed_id"]]]
        if error.get("skipped"):
            group["skipped"] += 1
            group["queried"] -= 1
        else:
            group["failed"] += 1
    return {
        "seeds_queried": queried,
        "board_postings": {"listed": sum(b["listed"] for b in board_report),
                           "matched": sum(b["matched"] for b in board_report),
                           "cut_by_cap": sum(b["cut"] for b in board_report)},
        "seeds_failed": len(errors) - skipped,
        "boards_recovered": recovery.recovered,
        "seeds_skipped": skipped + len(retired_seeds),
        "candidates": len(candidates),
        "requests": client.requests_made + sum(verify_requests.values()),
        "requests_by_domain": top_hosts(client.requests_by_host(), verify_requests),
        "requests_by_vendor": _merge_counts(client.requests_by_vendor(), verify_vendor_requests),
        "vendors_blocked": client.vendors_blocked(),
        "seed_groups": groups,
        "seeds_deprioritized": yield_stats["deprioritized"],
        "seeds_exploration_reserved": yield_stats["exploration_reserved"],
        "seeds_tail_reserved": yield_stats["tail_reserved"],
        "search_proposals_verified": search_verified,
        "search_proposals_added": search_added,
    }
