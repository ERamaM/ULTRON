"""Cross-process request budgets for interactive CLI searches."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from ultron.core import presets
from ultron.infra import home
from ultron.infra.file_lock import open_file_lock
from ultron.infra.fs import atomic_write_text, is_link
from ultron.infra.vendor_budget import VendorBudget
from ultron.profiles.store import SLUG_RE
from ultron.stages.http_factory import VENDOR_BLOCK_THRESHOLD

IDLE_SECONDS = 3600
MAX_STATE_BYTES = 1_000_000


class SearchBudgetError(RuntimeError):
    """The CLI could not read or update the shared request budget."""


def _read(path: Path) -> dict:
    try:
        if time.time() - path.stat().st_mtime >= IDLE_SECONDS:
            return {}
        with path.open("rb") as source:
            raw = source.read(MAX_STATE_BYTES + 1)
        if len(raw) > MAX_STATE_BYTES:
            raise SearchBudgetError("Interactive request budget is too large. Start a new search.")
        result = json.loads(raw)
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise SearchBudgetError("Interactive request budget is invalid. Start a new search.") from exc
    if not isinstance(result, dict):
        raise SearchBudgetError("Interactive request budget is invalid. Start a new search.")
    return result


@contextmanager
def cli_search_budget(profile: str, preset: str, *, new_search: bool = False) -> Iterator[tuple[VendorBudget, Path]]:
    """Load and lock one profile's budget until the command has finished with it."""
    if not SLUG_RE.fullmatch(profile):
        raise SearchBudgetError("An interactive request budget requires a valid profile slug.")
    profile_dir = home.ultron_home() / "toolkit" / profile
    state = profile_dir / "request_budget.json"
    lock = profile_dir / "request_budget.lock"
    # Only the budget's own file work is reported as SearchBudgetError: an error raised by the command inside the
    # ``with`` body propagates unchanged.
    with _budget_errors():
        if any(is_link(path) for path in (profile_dir.parent, profile_dir, state, lock)):
            raise SearchBudgetError("Interactive request budget paths must not be links.")
        profile_dir.mkdir(parents=True, exist_ok=True)
        lease = open_file_lock(lock, exclusive=True)
    with closing(lease):
        with _budget_errors():
            settings = presets.resolve(preset)
            budget = VendorBudget(
                max_requests=settings["max_requests_per_vendor"],
                max_requests_per_host=settings["max_requests_per_host"],
                block_threshold=VENDOR_BLOCK_THRESHOLD, state={} if new_search else _read(state),
                on_change=lambda current: _write_state(state, current.to_dict()),
            )
        yield budget, state
        # A new search replaces the previous budget only once its command succeeds: a command that
        # fails before any request (for example at the SearXNG gate) leaves the previous budget intact.
        if new_search:
            _write_state(state, budget.to_dict())


@contextmanager
def _budget_errors() -> Iterator[None]:
    try:
        yield
    except (OSError, sqlite3.Error) as exc:
        raise SearchBudgetError("Could not lock or update the interactive request budget.") from exc


def _write_state(state: Path, data: dict) -> None:
    with _budget_errors():
        atomic_write_text(state, json.dumps(data))
