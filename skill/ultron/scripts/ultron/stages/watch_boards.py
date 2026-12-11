"""The boards a profile watches: user-added boards, then boards whose postings this role family kept.

``watch`` re-queries them on later days and ``search`` lists their postings. A board key outside the seed
inventory still works through ``board_seed``.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, get_vendor_spec
from ultron.core.models import AtsBoardSeed
from ultron.infra import home
from ultron.profiles.families import load_profile_families, related_profiles, role_family
from ultron.seeds import load_inventory
from ultron.storage import ledger, watchlist

WATCH_PASS = "watch"


def siblings(profile_slug: str, profile: dict) -> list[str]:
    """Other profiles sharing the run's role family."""
    return related_profiles(profile_slug, role_family(profile), load_profile_families())


def watch_seeds(run: dict) -> list[AtsBoardSeed]:
    """The inventory seeds of the profile's watchlist (user-added boards, then boards with past keeps)."""
    if not (home.ultron_home() / "ultron.sqlite3").exists():
        return []
    profile = run.get("profile_snapshot") or {}
    inventory = {":".join(seed_identity(s.ats, s.board_identifier)): s for s in load_inventory(None)}
    try:
        with closing(ledger.connect()) as conn:
            watched = watchlist.watched(conn, run["profile_slug"], siblings(run["profile_slug"], profile))
            identifiers = watchlist.board_identifiers(conn, run["profile_slug"])
            missing = {item["seed_key"] for item in watched} - inventory.keys() - identifiers.keys()
            identifiers.update(_historical_lever_locators(conn, missing))
    except sqlite3.Error:
        return []
    out = []
    for item in watched:
        key = item["seed_key"]
        locator = identifiers.get(key, "")
        seed = inventory.get(key)
        if seed is None:
            seed = board_seed(key, item["company"], board_identifier=locator)
        elif locator and locator != seed.board_identifier:
            seed = seed.model_copy(update={"board_identifier": locator})
        if seed is not None:
            out.append(seed)
    return out


def _historical_lever_locators(conn: sqlite3.Connection, missing: set[str]) -> dict[str, str]:
    lever_keys = {key for key in missing if key.startswith("lever:")}
    if not lever_keys:
        return {}
    locators = {}
    for key, url in watchlist.lever_posting_urls(conn):
        if key not in lever_keys:
            continue
        seed = extract_seed_from_url(url, "")
        if seed is None or ":".join(seed_identity(seed.ats, seed.board_identifier)) != key:
            continue
        locators[key] = seed.board_identifier
        lever_keys.remove(key)
        if not lever_keys:
            break
    return locators


def blocked_seed_keys(profile_slug: str) -> set[str]:
    """Return explicit exclusions when the profile's ledger is available."""
    if not (home.ultron_home() / "ultron.sqlite3").exists():
        return set()
    try:
        with closing(ledger.connect()) as conn:
            return watchlist.blocked(conn, profile_slug)
    except sqlite3.Error:
        return set()


def board_seed(key: str, company: str = "", *, board_identifier: str = "") -> AtsBoardSeed | None:
    """A board seed for a ``vendor:board`` key outside the inventory, or ``None`` for an unknown vendor."""
    vendor, _, board = key.partition(":")
    board = board_identifier or board
    if get_vendor_spec(vendor) is None or not board:
        return None
    try:
        return AtsBoardSeed(seed_id=f"api_{vendor}_{board}", company=company or board, ats=vendor,
                            board_identifier=board, enabled=True, priority=200, tags=["watchlist"])
    except ValueError:
        return None
