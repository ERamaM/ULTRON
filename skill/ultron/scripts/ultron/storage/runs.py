"""Run directories, stage bookkeeping and JSONL helpers."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from ultron.core import presets
from ultron.core.discovery.query_plan import blocked_site_scopes, build_query_plan
from ultron.infra import home
from ultron.infra.file_lock import open_file_lock
from ultron.profiles import store as profiles
from ultron.storage import extension_recovery

GATHER_META_FILE = "gather_meta.json"
SEARCH_PROPOSALS_FILE = "seed_proposals_from_search.jsonl"
_CANDIDATE_INPUT_FILES = ("candidates.jsonl", SEARCH_PROPOSALS_FILE)
_RUN_INPUT_LOCK = ".sweep.lock"
RUN_ID_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}", re.ASCII)  # always used with fullmatch
STAGES = ("new", "seeds", "discover_feeds", "discover_ats", "candidates", "fetch", "filter", "evaluate", "finalize")
# A tuple value means "any of these stages must be done".
MODES = ("sweep", "scout")
DEFAULT_MODE = "sweep"
STAGE_REQUIRES: dict[str, str | tuple[str, ...]] = {
    "fetch": ("discover_ats", "discover_feeds"),
    "filter": "fetch",
    "extend": "filter",
    "finalize": "filter",
}


class StageOrderError(Exception):
    """Raised when a run stage executes before required prerequisite artifacts exist."""
    def __init__(self, stage: str, missing: str = ""):
        self.stage = stage
        self.missing = missing
        detail = f"stage {stage!r} requires {missing!r} to be done first" if missing else f"stage {stage!r} out of order"
        super().__init__(detail)


class RunNotFoundError(FileNotFoundError):
    """Raised when a referenced run directory or ``run.json`` does not exist."""


class RunInputBusy(RuntimeError):
    """The run's candidate inputs are being used by another command."""


@contextmanager
def lock_candidate_inputs(run_id: str) -> Iterator[Path]:
    """Lock the run's candidate inputs and repair old interrupted appends before allowing access."""
    load_run(run_id)  # Reject a missing run before creating a lock file.
    out_dir = run_dir(run_id)
    try:
        lease = open_file_lock(out_dir / _RUN_INPUT_LOCK, exclusive=True, timeout=0.1)
    except sqlite3.OperationalError as exc:
        raise RunInputBusy(f"candidate inputs for run {run_id} are already in use") from exc
    with closing(lease):
        extension_recovery.recover(out_dir)
        _recover_candidate_inputs(out_dir)
        yield out_dir


def _runs_root() -> Path:
    return home.ultron_home() / "runs"


def run_dir(run_id: str) -> Path:
    """Folder of ``run_id``; an id that is not ``YYYYMMDD-HHMMSS-xxxxxx`` raises ``RunNotFoundError``."""
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise RunNotFoundError(f"run not found: {run_id!r} (run ids look like YYYYMMDD-HHMMSS-xxxxxx)")
    return _runs_root() / run_id


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _write_run(run_id: str, data: dict) -> None:
    _atomic_write(run_dir(run_id) / "run.json", json.dumps(data, ensure_ascii=False, indent=2))


def run_mode(run: dict) -> str:
    """The mode of a loaded run; runs created before modes existed are sweep runs."""
    return run.get("mode") or DEFAULT_MODE


def new_run(
    profile_slug: str, preset: str, overrides: dict | None = None, *, mode: str = DEFAULT_MODE,
    saved_search_id: str | None = None,
) -> str:
    """Create a new run folder with resolved preset settings and return its run ID.

    ``mode`` is ``sweep`` (the planned search over stored boards) or ``scout`` (a shortlist the agent judged and
    saved). It raises ``ValueError`` for an unknown mode. ``saved_search_id`` ties the run to the saved search
    that started it. A sweep run stores its web-search ``query_plan`` so later steps can read it back, and the
    profile's site scopes on a blocked host that the plan left out (``dropped_site_scopes``). A profile that fails
    validation raises ``ProfileInvalidError`` before any run folder is created.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode!r} (choose from {', '.join(MODES)})")
    settings = presets.resolve(preset)
    if overrides:
        settings.update(presets.validate_overrides(overrides, settings))
        # Lowering only max_roles keeps the settings consistent (min_roles is not read by any stage).
        settings["min_roles"] = min(settings["min_roles"], settings["max_roles"])
    snapshot = profiles.load_search_profile(profile_slug)
    now = datetime.now(UTC)
    run_id = f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    record = {
        "run_id": run_id,
        "profile_slug": profile_slug,
        "preset": preset,
        "mode": mode,
        "settings": settings,
        "profile_snapshot": snapshot,
        "stages_done": [],
        "created_at": now.isoformat(),
        **({"saved_search_id": saved_search_id} if saved_search_id is not None else {}),
        **({"query_plan": build_query_plan(snapshot, settings["max_search_queries"])} if mode == "sweep" else {}),
        **({"dropped_site_scopes": dropped} if mode == "sweep" and (dropped := blocked_site_scopes(snapshot)) else {}),
    }
    text = json.dumps(record, ensure_ascii=False, indent=2)  # fails here, before the run folder exists
    folder = run_dir(run_id)
    folder.mkdir(parents=True)
    try:
        _atomic_write(folder / "run.json", text)
    except BaseException:
        with suppress(OSError):
            folder.rmdir()
        raise
    return run_id


def load_run(run_id: str) -> dict:
    """Load and return ``run.json`` for ``run_id``."""
    path = run_dir(run_id) / "run.json"
    if not path.is_file():
        raise RunNotFoundError(f"run not found: {run_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def list_runs() -> list[dict]:
    """List recorded runs ordered newest first."""
    out = []
    for path in sorted(_runs_root().glob("*/run.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({**{k: data.get(k) for k in ("run_id", "profile_slug", "preset", "created_at", "stages_done")},
                    "mode": run_mode(data)})
    return out


def mark_stage(run_id: str, stage: str, *, web_inputs_changed: bool = False) -> None:
    """Record stage completion and track new hits added after a standalone discovery or fetch."""
    data = load_run(run_id)
    pending = set(data.get("pending_web_inputs", []))
    if web_inputs_changed:
        pending.update({"discover_ats", "fetch"}.intersection(data["stages_done"]))
    pending.discard(stage)
    if stage in data["stages_done"] and sorted(pending) == data.get("pending_web_inputs", []):
        return
    if pending:
        data["pending_web_inputs"] = sorted(pending)
    else:
        data.pop("pending_web_inputs", None)
    if stage not in data["stages_done"]:
        data["stages_done"].append(stage)
    _write_run(run_id, data)


def begin_fetch(run_id: str) -> dict:
    """Count even interrupted attempts before spending any of this run's request allowance."""
    data = load_run(run_id)
    data["fetch_attempts"] = data.get("fetch_attempts", 0) + 1
    _write_run(run_id, data)
    return data


def invalidate_stages(run_id: str, *stages: str) -> None:
    """Clear completion markers before replacing the artifacts they depend on."""
    data = load_run(run_id)
    previous = data.get("stages_done", [])
    current = [stage for stage in previous if stage not in stages]
    if current != previous:
        if "fetch" in stages:
            data.pop("changed_reviews", None)
        data["stages_done"] = current
        _write_run(run_id, data)


def require_stage(run_id: str, stage: str) -> None:
    """Check that ``stage`` (the stage about to run) may run now.

    Dependencies (``STAGE_REQUIRES``): fetch needs discover_ats or discover_feeds (either one),
    filter needs fetch, finalize needs filter.
    Stages without a declared dependency are a no-op. Raises ``StageOrderError`` if no prerequisite is in
    ``stages_done``.
    """
    needed = STAGE_REQUIRES.get(stage)
    if needed is None:
        return
    options = (needed,) if isinstance(needed, str) else tuple(needed)
    done = load_run(run_id)["stages_done"]
    if not any(option in done for option in options):
        raise StageOrderError(stage, " or ".join(options))


def _dump(row: BaseModel | dict) -> str:
    data = row.model_dump(mode="json") if isinstance(row, BaseModel) else row
    return json.dumps(data, ensure_ascii=False)


def write_jsonl(path: Path | str, rows: Iterable[BaseModel | dict]) -> int:
    """Atomically write an iterable of rows or models to a JSONL file."""
    lines = [_dump(row) for row in rows]
    _atomic_write(Path(path), "".join(line + "\n" for line in lines))
    return len(lines)


def append_jsonl(path: Path | str, rows: Iterable[BaseModel | dict]) -> int:
    """Append serialized JSONL lines to ``path``, creating parents if needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [_dump(row) for row in rows]
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("".join(line + "\n" for line in lines))
    return len(lines)


def jsonl_lines(text: str) -> list[str]:
    """Split JSONL text into records on newlines only.

    ``str.splitlines()`` also breaks on U+2028, U+2029, U+0085 and other separators that
    ``json.dumps(ensure_ascii=False)`` leaves raw inside string values (posting bodies contain them).
    """
    return text.split("\n")


def read_jsonl(path: Path | str) -> list[dict]:
    """Read a JSONL file into a list of dictionaries, or return empty if missing."""
    path = Path(path)
    if not path.is_file():
        return []
    return _load_jsonl(path.read_text(encoding="utf-8"))


def _load_jsonl(text: str) -> list[dict]:
    return [json.loads(line) for line in jsonl_lines(text) if line.strip()]


def _recover_candidate_inputs(out_dir: Path) -> None:
    """Discard only an invalid unterminated tail from the run's older append-written inputs.

    Callers hold the run's candidate-input lock. Complete rows remain strictly parsed, and a valid
    final row is retained even without its newline.
    """
    for name in _CANDIDATE_INPUT_FILES:
        path = out_dir / name
        if not path.is_file():
            continue
        with path.open("rb") as handle:
            if handle.seek(0, os.SEEK_END) == 0:
                continue
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) == b"\n":
                continue
            handle.seek(0)
            prefix, newline, tail = handle.read().rpartition(b"\n")
        try:
            _load_jsonl(tail.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            text = (prefix + newline).decode("utf-8")
            _load_jsonl(text)
            _atomic_write(path, text)


def read_jsonl_skipping_damaged(path: Path | str) -> list[dict]:
    """Read a JSONL file like ``read_jsonl``, skipping lines that are not JSON (a line cut off mid-write)."""
    path = Path(path)
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in jsonl_lines(path.read_text(encoding="utf-8", errors="replace")):
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows
