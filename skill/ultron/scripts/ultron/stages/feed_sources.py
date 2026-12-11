"""The job feeds ULTRON reads: the enabled sources of the bundled ``feeds.yaml`` (shared by ``discover feeds`` and the watch)."""

from __future__ import annotations

import yaml

from ultron.core.feeds.collectors import COLLECTORS
from ultron.core.rules.geography import location_scope, profile_home_places
from ultron.core.rules.term_matching import normalize_text
from ultron.infra import home

ROLE_SOURCE_PREFIX = "role_"


def load_sources() -> list[dict]:
    """Enabled sources of the bundled ``feeds.yaml`` that have a known parser."""
    path = home.data_dir() / "feeds.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = data.get("sources", []) if isinstance(data, dict) else []
    return [
        s for s in rows
        if isinstance(s, dict) and s.get("enabled", True) and s.get("id") and s.get("parser") in COLLECTORS
    ]


def source_matches_profile(source: dict, criteria: dict) -> bool:
    """Whether a source covers an explicit preferred location or has no location restriction."""
    allowed = source.get("scope_locations")
    if not allowed:
        return True
    # Keep country suffixes in city-and-country labels too; the home-place normalizer removes commas.
    raw_places = location_scope({"criteria": criteria})["preferred"]
    pieces = (normalize_text(piece).strip() for place in raw_places for piece in place.split(","))
    return any(place in allowed for place in profile_home_places(criteria)) or any(piece in allowed for piece in pieces)
