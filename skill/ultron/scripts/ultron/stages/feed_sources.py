"""The job feeds ULTRON reads: the enabled sources of the bundled ``feeds.yaml`` (shared by ``discover feeds`` and the watch)."""

from __future__ import annotations

import yaml

from ultron.core.feeds.collectors import COLLECTORS
from ultron.infra import home


def load_sources() -> list[dict]:
    """Enabled sources of the bundled ``feeds.yaml`` that have a known parser."""
    path = home.data_dir() / "feeds.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = data.get("sources", []) if isinstance(data, dict) else []
    return [
        s for s in rows
        if isinstance(s, dict) and s.get("enabled", True) and s.get("id") and s.get("parser") in COLLECTORS
    ]
