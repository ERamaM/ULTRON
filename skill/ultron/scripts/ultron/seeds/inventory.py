"""Seed inventory: the auto-seed file, bundled packs and their row parsing.

Seed identity: ``seed_id == f"{ats}:{board}"`` where ``(ats, board)`` is
``ultron.core.ats.identity.seed_identity`` (vendor and board lowercased, Workday keeps
its case-sensitive site path). The same pair is the dedup key.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

import yaml

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import board_display_name, extract_seed_from_url, plausible_company_name
from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR, successfactors_host
from ultron.core.ats.vendors import SUPPORTED_ATS_NAMES
from ultron.core.models import AtsBoardSeed
from ultron.core.sectors import seed_sector_values
from ultron.infra import home
from ultron.seeds.naming import company_key

logger = logging.getLogger(__name__)


_TRUE = {"1", "true", "yes", "y", "on", "si", "sí"}
_FALSE = {"0", "false", "no", "n", "off"}


def make_seed_id(ats: str, board: str) -> str:
    """Format canonical ``<vendor>:<identifier>`` seed key."""
    vendor, ident = seed_identity(ats, board)
    return f"{vendor}:{ident}"


def auto_seeds_path() -> Path:
    """Return path to ``$ULTRON_HOME/seeds/auto_seeds.yaml``."""
    return home.ultron_home() / "seeds" / "auto_seeds.yaml"


def packs_dir() -> Path:
    """Return the bundled directory containing seed-pack YAML files."""
    return home.data_dir() / "seed_packs"


def _coerce_bool(value: object, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _coerce_int(value: object, default: int) -> int:
    try:
        return default if value is None or str(value).strip() == "" else int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _tags(value: object) -> list[str]:
    raw = value.split(",") if isinstance(value, str) else list(value) if isinstance(value, (list, tuple, set)) else []
    return list(dict.fromkeys(str(t).strip() for t in raw if str(t or "").strip()))


def _stored_company(value: object, board: str) -> str:
    """A stored row's company name, or the name its board spells when the stored one is a sentence or a URL."""
    company = str(value or "").strip()
    if not company or plausible_company_name(company):
        return company or board
    return board_display_name(board) or board


def parse_rows(rows: list) -> list[AtsBoardSeed]:
    """Parse raw YAML row dictionaries into ``AtsBoardSeed`` objects."""
    seeds: list[AtsBoardSeed] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ats = str(row.get("ats", "")).strip().lower()
        board = str(row.get("board_identifier", "")).strip()
        try:
            seed_id = make_seed_id(ats, board)
            seed = AtsBoardSeed(
                seed_id=seed_id,
                company=_stored_company(row.get("company"), board),
                ats=ats,
                board_identifier=board,
                enabled=_coerce_bool(row.get("enabled", True)),
                priority=_coerce_int(row.get("priority", 100), 100),
                tags=_tags(row.get("tags", [])),
                profiles=row.get("profiles") or [],
                sectors=seed_sector_values(row.get("sectors", []), seed_id=seed_id, logger=logger),
                country_scope=str(row.get("country_scope", "EU")).strip() or "EU",
                source_type=str(row.get("source_type", "manual_yaml")).strip() or "manual_yaml",
                source_label=str(row.get("source_label", "Manual YAML")).strip() or "Manual YAML",
                source_url=str(row.get("source_url", "")).strip(),
                verification=row.get("verification") or {},
            )
        except (ValueError, TypeError) as exc:  # invalid row: skip, never abort the inventory
            logger.warning("Skipping invalid seed row ats=%s board=%s error=%s", ats, board, type(exc).__name__)
            continue
        if seed.company and seed.board_identifier:
            seeds.append(seed)
    return seeds


def read_yaml_seeds(path: Path) -> list[AtsBoardSeed]:
    """Read ``AtsBoardSeed`` entries from a YAML file, or return an empty list."""
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        logger.warning("Invalid seed file file=%s", path.name)
        return []
    rows = data.get("seeds", []) if isinstance(data, dict) else []
    return parse_rows(rows) if isinstance(rows, list) else []


def _read_pack_seeds() -> list[AtsBoardSeed]:
    seeds: list[AtsBoardSeed] = []
    for file in sorted(packs_dir().glob("*.yaml")):
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict) or (data.get("pack") or {}).get("usage") != "active":
            continue
        rows = data.get("seeds", [])
        if isinstance(rows, list):
            seeds.extend(parse_rows(rows))
    return seeds


def inventory_rows(
    profile_slug: str | None, related: Iterable[str] = (), *, retired: bool = False,
    extra: Iterable[str] = (),
) -> list[AtsBoardSeed]:
    """Every enabled row of ``load_inventory`` in its order, before dedup: one board may appear more than once.

    ``discover`` ranks each row and keeps a board's best one, so a related profile's verified row (for example
    stored for Europe) is not hidden by the same board's pack row stored for another region.
    ``extra`` (seed ids) adds the confirmed auto seeds of any other profile with those ids:
    the board catalog offers them across role families (``stages.board_catalog``).
    Set retired=True to return only seeds whose vendors have been retired.
    """
    auto = [s for s in read_yaml_seeds(auto_seeds_path()) if s.enabled]
    shared: list[AtsBoardSeed] = []
    if profile_slug is not None:
        others = set(related) - {profile_slug}
        offered = frozenset(extra)
        shared = [s for s in auto if profile_slug not in s.profiles and not is_unconfirmed(s)
                  and (others.intersection(s.profiles) or make_seed_id(s.ats, s.board_identifier) in offered)]
        auto = [s for s in auto if profile_slug in s.profiles]
    rows = [*auto, *(s for s in _read_pack_seeds() if s.enabled), *shared]
    return [seed for seed in rows if (seed.ats not in SUPPORTED_ATS_NAMES) == retired]


def load_inventory(
    profile_slug: str | None, related: Iterable[str] = (), *, retired: bool = False,
) -> list[AtsBoardSeed]:
    """Enabled seeds: auto seeds linked to the profile first, then the bundled packs, then related seeds.

    Related seeds are confirmed auto seeds linked to one of the ``related`` profiles (profiles of the same role
    family) and not to this one; unconfirmed (guessed) boards of other profiles stay out. Other auto seeds are
    left out. With ``profile_slug=None`` every auto seed comes first. Dedup key is ``seed_identity`` (first
    occurrence wins), so a board that is also in a pack keeps its pack row.
    Set retired=True to return retired boards for diagnostics instead.
    """
    out: dict[tuple[str, str], AtsBoardSeed] = {}
    for seed in inventory_rows(profile_slug, related, retired=retired):
        out.setdefault(seed_identity(seed.ats, seed.board_identifier), seed)
    return list(out.values())


def successfactors_inventory_hosts() -> frozenset[str]:
    """Read the exact hosts of enabled SAP seeds saved by verification."""
    return frozenset(host for seed in read_yaml_seeds(auto_seeds_path())
                     if seed.enabled and seed.ats == SUCCESSFACTORS_VENDOR
                     and (host := successfactors_host(seed.board_identifier)))


# Seeds stored without confirmed ownership of the board.
UNCONFIRMED_SEED_PRIORITY = 900
UNCONFIRMED_SOURCE_TYPE = "guessed_unconfirmed"
OTHER_COMPANY_SOURCE_TYPE = "guessed_other_company"


def is_unconfirmed(seed: AtsBoardSeed) -> bool:
    """Return True if this row does not confirm that ``seed``'s company owns the board.

    Rows tagged as guessed, or verified by a guess, an aggregator link or an unproven tenant claim, are unconfirmed.
    Rows stored before the verification method was recorded (no ``method``) are judged by where they came from:
    feed rows were always found by guessing from a company name, so they stay unconfirmed. An agent row whose
    ``source_url`` is a link to this very board was verified from that link, like an ``explicit`` proposal, so it is
    confirmed. Any other legacy agent row may come from a slug or tenant-name guess the old verifier accepted, so
    it stays unconfirmed until a new verification confirms it.
    """
    if seed.source_type in {UNCONFIRMED_SOURCE_TYPE, OTHER_COMPANY_SOURCE_TYPE}:
        return True
    method = seed.verification.get("method")
    if method:
        return method in ("guess", "aggregator_page", "unconfirmed")
    if seed.source_type == "agent_generated":
        return not _links_own_board(seed)
    return seed.source_type in {"feed_hint", "feed_company"}


def _links_own_board(seed: AtsBoardSeed) -> bool:
    """Whether ``seed.source_url`` is a vendor URL of this very board."""
    hit = extract_seed_from_url(seed.source_url, "") if seed.source_url.startswith("https://") else None
    return hit is not None and seed_identity(hit.ats, hit.board_identifier) == seed_identity(
        seed.ats, seed.board_identifier)


def confirmed_board_claims(rows: Iterable[AtsBoardSeed]) -> frozenset[tuple[str, str]]:
    """``(seed id, company key)`` of every row in ``rows`` that confirms its board.

    Ownership belongs to the board, not to one row: a board a bundled pack lists is confirmed for an auto row
    that names the same company, even when that auto row wins the profile's ranking.
    """
    return frozenset((make_seed_id(s.ats, s.board_identifier), company_key(s.company))
                     for s in rows if not is_unconfirmed(s))


def is_unconfirmed_board(seed: AtsBoardSeed, claims: frozenset[tuple[str, str]]) -> bool:
    """Whether ``seed`` is unconfirmed and no row of ``confirmed_board_claims`` confirms its board for its company."""
    return is_unconfirmed(seed) and (
        make_seed_id(seed.ats, seed.board_identifier), company_key(seed.company)) not in claims


def unconfirmed_board_ids(rows: Iterable[AtsBoardSeed]) -> frozenset[str]:
    """Seed ids of the boards in ``rows`` with a row that ``is_unconfirmed_board`` (``rows`` read once)."""
    rows = list(rows)
    claims = confirmed_board_claims(rows)
    return frozenset(make_seed_id(s.ats, s.board_identifier) for s in rows if is_unconfirmed_board(s, claims))
