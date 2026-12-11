"""The board catalog offered across role families: boards any profile verified, ranked by the titles they list.

Boards verified for one profile (and pack boards of another sector) are offered to a profile of another role
family when their region fits: a board whose recorded titles include the profile's role family (a finance title on
a board an engineering profile found) ranks right after the profile's same-family related boards. A large board
verified for another profile (``BROAD_MIN_LISTED`` postings or more when listed or verified: a mid or large employer
hiring across departments) without such a title only fills the capacity left after every other group, like boards
stored for another region, and never counts toward a cold start; once its listing shows no title even naming one of
the profile's distinctive role words, it is no longer offered. Pack boards of another sector are offered only with
family titles. Within every group, boards that list the profile's family go before boards not yet observed, which go
before boards observed listing none of it.

A board linked to the profile only through a profile that shares a role word with it, not its family label or a
vocabulary pack ("materials scientist" and "data scientist"), needs evidence too: it keeps its related rank only when
its titles list the profile's family or the profile kept a posting from it. Otherwise it only fills leftover capacity
and never counts toward the seed target, and once its listing shows no title even naming one of the profile's
distinctive role words it is no longer queried for the profile.

The family of a title is decided from the titles ``storage.board_catalog`` recorded, never with a request: titles
naming one of the profile's distinctive role words are confirmed with the profile's title matcher, at most
``FAMILY_CHECK_BUDGET`` checks per call, and the counts are cached in the ledger under the profile's fingerprint.
After an upgrade, legacy misses with multiple candidate titles are checked again from the saved titles within
that same budget.
Boards still waiting for a check have no family count until a later call. Confirmed matches and misses with
at most one candidate remain usable.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass

from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.infra import home
from ultron.profiles.families import FAMILY_CHECKS_PER_BOARD, distinctive_words, family_fingerprint, family_title_hits
from ultron.seeds.inventory import auto_seeds_path, is_unconfirmed, make_seed_id, read_yaml_seeds
from ultron.storage import ledger
from ultron.storage.board_catalog import (
    BoardListing,
    read_family_counts,
    read_listings,
    store_family_count,
    title_sample,
)

CATALOG_GROUP = "catalog"
# After the related boards of the same role family (2), before the profile's own manual (3) and feed (4) boards.
CATALOG_FAMILY_RANK = 2.5
# ``stages.discover.WIDE_SCOPE_RANK``: picked only with the seed and host capacity the fitting boards left.
CATALOG_BROAD_RANK = 5
# ``stages.discover.EXCLUDED_RANK``: never queried.
CATALOG_EXCLUDED_RANK = 6
# Postings a board must list to count as a mid or large employer hiring across departments.
BROAD_MIN_LISTED = 30
# Title-matcher checks per call (about 10 ms each); boards left unchecked are counted by a later call.
FAMILY_CHECK_BUDGET = 600


@dataclass(frozen=True, slots=True)
class CatalogOffer:
    """Seed keys of catalog boards for one profile: listing its family, large without it, and observed without it."""

    family: frozenset[str] = frozenset()
    broad: frozenset[str] = frozenset()
    misses: frozenset[str] = frozenset()
    # Observed boards none of whose titles even names one of the profile's distinctive role words.
    unnamed: frozenset[str] = frozenset()

    @property
    def keys(self) -> frozenset[str]:
        """Every board the catalog offers."""
        return self.family | self.broad

    def rank(self, seed, key: str, base: tuple, *, linked: bool, fits: Callable[[object], bool],
             broad: bool = True, word_linked: bool = False, kept: bool = False) -> tuple:
        """``base`` (``stages.discover._rank``'s order and group), or the catalog's when it offers the board higher.

        ``linked``: the row belongs to the profile or a related profile of its family, which the catalog leaves
        alone. ``word_linked``: the row belongs only to profiles related by a shared role word (``word_linked_rank``;
        ``kept``: the profile kept a posting from the board). An auto row of another profile (it has profiles) is
        offered only by the catalog, else excluded. ``fits`` tells whether the row's stored region fits the profile;
        ``broad=False`` leaves large boards without family titles out.
        """
        if linked:
            return base
        if word_linked:
            return self.word_linked_rank(key, base, kept=kept, broad=broad)
        offered = None
        verified_row = bool(getattr(seed, "profiles", None))
        if key in self.family and fits(seed):
            offered = (CATALOG_FAMILY_RANK, CATALOG_GROUP)
        elif broad and verified_row and key in self.broad and fits(seed):
            offered = (CATALOG_BROAD_RANK, CATALOG_GROUP)
        if verified_row:
            return offered or (CATALOG_EXCLUDED_RANK, "excluded")
        return offered if offered is not None and offered[0] < base[0] else base

    def word_linked_rank(self, key: str, base: tuple, *, kept: bool = False, broad: bool = True) -> tuple:
        """``base`` for a board linked only by a shared role word when it lists the profile's family (or ``kept``).

        Otherwise the broad rank (leftover capacity, never counted toward the seed target), or excluded once its
        listing names none of the profile's distinctive role words, or when ``broad`` is false.
        """
        if kept or key in self.family or base[0] >= CATALOG_BROAD_RANK:
            return base
        if not broad or key in self.unnamed:
            return CATALOG_EXCLUDED_RANK, "excluded"
        return CATALOG_BROAD_RANK, CATALOG_GROUP

    def family_order(self, key: str) -> int:
        """0: the board lists the profile's family; 1: not observed; 2: observed listing none of it."""
        if key in self.family:
            return 0
        return 2 if key in self.misses else 1


def build_offer(listings: Mapping[str, BoardListing], counts: Mapping[str, tuple[int, int]],
                verified_sizes: Mapping[str, int] | None = None) -> CatalogOffer:
    """The offer from recorded ``listings``, the profile's family ``counts`` (seed key -> ``(candidates, matched)``)
    and the posting counts boards had when verified (``verified_sizes``, used for boards never listed).

    A board is large from its listing, else from its verification; one whose counted titles never even name a
    distinctive role word of the profile (no candidate) is not offered as large.
    """
    family = frozenset(key for key, (_candidates, matched) in counts.items() if matched > 0)
    misses = frozenset(key for key, (_candidates, matched) in counts.items() if matched <= 0)
    unnamed = frozenset(key for key, (candidates, matched) in counts.items() if candidates <= 0 and matched <= 0)
    sizes = {**(verified_sizes or {}), **{key: row.listed for key, row in listings.items()}}
    broad = frozenset(key for key, size in sizes.items() if size >= BROAD_MIN_LISTED and key not in family
                      and counts.get(key, (1, 0))[0] > 0)
    return CatalogOffer(family=family, broad=broad, misses=misses, unnamed=unnamed)


def verified_board_sizes() -> dict[str, int]:
    """Posting counts that confirmed auto seeds had when verified, by seed key (no request, no ledger)."""
    sizes: dict[str, int] = {}
    for seed in read_yaml_seeds(auto_seeds_path()):
        try:
            postings = int((seed.verification or {}).get("postings") or 0)
        except (TypeError, ValueError):
            continue
        if seed.enabled and seed.profiles and not is_unconfirmed(seed) and postings > 0:
            key = make_seed_id(seed.ats, seed.board_identifier)
            sizes[key] = max(postings, sizes.get(key, 0))
    return sizes


def family_words(matcher: RoleFamilyTitles) -> frozenset[str]:
    """The distinctive words of the role terms ``matcher`` really matches titles with.

    These are the profile's role focus terms, else its target titles (and their synonyms), else its vocabulary pack's
    default role and title terms, so a profile with target titles but no focus terms still narrows titles.
    """
    pack_terms = () if matcher.role_terms else matcher.vocabulary.role_terms
    return distinctive_words((*matcher.role_terms, *matcher.title_vocabulary.role_terms, *pack_terms))


def count_missing_families(listings: Mapping[str, BoardListing], counted: Mapping[str, object],
                           words: frozenset[str], matches: Callable[[str], bool], budget: int = FAMILY_CHECK_BUDGET,
                           ) -> dict[str, tuple[int, int]]:
    """``{seed_key: (candidates, matched)}`` for listings not in ``counted``, largest boards first.

    Stops before a board whose checks could exceed ``budget`` matcher calls; boards without a title naming one of
    the profile's distinctive role words cost no check.
    """
    calls = 0

    def counted_match(title: str) -> bool:
        nonlocal calls
        calls += 1
        return matches(title)

    out: dict[str, tuple[int, int]] = {}
    for key, row in sorted(listings.items(), key=lambda item: (-item[1].listed, item[0])):
        if key in counted:
            continue
        if calls >= budget:
            break
        left = budget - calls
        candidates, matched = family_title_hits(list(row.titles), words, counted_match,
                                                max_checks=min(FAMILY_CHECKS_PER_BOARD, left))
        if not matched and min(candidates, FAMILY_CHECKS_PER_BOARD) > left:
            break  # only part of its titles were checked: a miss is not certain, so a later call counts it
        out[key] = (candidates, matched)
    return out


def load_catalog_offer(profile_slug: str, profile: dict | None, *, count_missing: bool = True) -> CatalogOffer:
    """The catalog offer for a profile from the ledger and the inventory's verified posting counts.

    Before the first finalize no ledger is read or created: only large verified boards are offered. With
    ``count_missing`` off, boards not counted yet are not counted now, so the offer is a read-only snapshot.
    """
    if not profile:
        return CatalogOffer()
    sizes = verified_board_sizes()
    if not (home.ultron_home() / "ultron.sqlite3").exists():
        return build_offer({}, {}, sizes)
    try:
        with closing(ledger.connect()) as conn:
            listings = read_listings(conn)
            if not listings:
                return build_offer({}, {}, sizes)
            fingerprint = family_fingerprint(profile)
            counts = read_family_counts(conn, profile_slug, fingerprint,
                                        legacy_fingerprint=family_fingerprint(profile, legacy=True))
            matcher = RoleFamilyTitles.from_profile(profile)
            fresh = (count_missing_families(listings, counts, family_words(matcher), matcher.matches)
                     if count_missing else {})
            if fresh:
                with conn:
                    for key, (candidates, matched) in fresh.items():
                        store_family_count(conn, key, profile_slug, fingerprint, candidates=candidates,
                                           matched=matched)
            counts = {**counts, **fresh}
    except sqlite3.Error:
        return build_offer({}, {}, sizes)
    return build_offer(listings, counts, sizes)


def listing_row(seed_key: str, company: str, titles: list[str], profile: dict, matcher: RoleFamilyTitles) -> dict:
    """The ``storage.board_catalog.LISTINGS_FILE`` row of one queried board (its titles sampled, all counted).

    The run profile's family count comes from the title sample with its title-only ``matcher``, exactly as
    ``count_missing_families`` counts it for other profiles, so the cached count never depends on the run's location
    or remote filters.
    """
    sample = title_sample(titles)
    candidates, matched = family_title_hits(sample, family_words(matcher), matcher.matches)
    return {"seed_key": seed_key, "company": company, "listed": len(titles), "matched": matched,
            "candidates": candidates, "fingerprint": family_fingerprint(profile), "titles": sample}
