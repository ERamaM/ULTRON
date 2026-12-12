"""Recover an interrupted publication of an optional Full search extension under the run lock."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import suppress
from pathlib import Path

from ultron.infra.fs import atomic_write_bytes, atomic_write_text, is_link

SWEEP_STATE_FILE = "sweep_state.json"
# The in-progress marker goes in first. Restore it last so recovery itself can be interrupted.
FILES = (
    "run.json", SWEEP_STATE_FILE, "candidates.jsonl", "postings.jsonl", "fetch_errors.jsonl",
    "kept.jsonl", "ambiguous.jsonl", "discarded.jsonl", "evaluations.jsonl",
)
_MARKER = "pending_extension"


def _digest(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage_marker(directory: Path, staged: Path, run: dict) -> None:
    """Bind the intermediate run file to the private backups made by publish_files before replacement."""
    previous = {name: _digest(directory / name) for name in FILES if (directory / name).is_file()}
    marker = {"work": staged.parent.name, "previous": previous}
    stages = [s for s in run["stages_done"] if s not in {"fetch", "filter", "evaluate"}]
    atomic_write_text(staged / "run.json", json.dumps({**run, _MARKER: marker, "stages_done": stages}))
    # Include the already claimed allowance in the backups. The sweep updates its inputs before committing.
    atomic_write_bytes(staged / SWEEP_STATE_FILE, (directory / SWEEP_STATE_FILE).read_bytes())


def _checked_backup(directory: Path, marker: dict) -> tuple[Path, dict]:
    name = marker.get("work") if isinstance(marker, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"\.extend-[a-zA-Z0-9_-]{1,48}", name):
        raise ValueError("Invalid extension recovery marker")
    work = directory / name
    saved = work / "previous"
    previous = marker.get("previous")
    if (is_link(work) or is_link(saved) or not isinstance(previous, dict)
            or not {"run.json", SWEEP_STATE_FILE} <= previous.keys() <= set(FILES)):
        raise ValueError("Missing or invalid extension backup")
    for filename, digest in previous.items():
        path = saved / filename
        if is_link(path) or not path.is_file() or _digest(path) != digest:
            raise ValueError("Cannot verify extension backup")
    return saved, previous


def recover(directory: Path) -> None:
    """Restore the exact earlier queue after a process died, keeping its extension allowance spent."""
    marker = json.loads((directory / "run.json").read_text(encoding="utf-8")).get(_MARKER)
    if marker is None:
        return
    saved, previous = _checked_backup(directory, marker)
    for name in reversed(FILES):
        if name in previous:
            atomic_write_bytes(directory / name, (saved / name).read_bytes())
        else:
            (directory / name).unlink(missing_ok=True)
    # Only delete the verified, redundant backups. Never traverse or remove unrelated files.
    with suppress(OSError):
        for name in previous:
            (saved / name).unlink()
        saved.rmdir()
        staged = saved.parent / "staged"
        if not is_link(staged):
            for name in FILES:
                (staged / name).unlink(missing_ok=True)
            staged.rmdir()
        saved.parent.rmdir()
