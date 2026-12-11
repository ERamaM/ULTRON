"""The per-profile posting cache file: locked appends, reads that skip torn lines, and size-bounded compaction."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from contextlib import closing
from pathlib import Path

from ultron.infra.file_lock import open_file_lock
from ultron.infra.fs import atomic_write_text
from ultron.storage import runs

LOCK_SUFFIX = ".lock"
# Past this size an append rewrites the file with one merged row per posting, newest first kept, to half of it.
COMPACT_BYTES = 8_000_000

Merge = Callable[[list[dict]], dict[str, dict]]


def read_cache_rows(path: Path) -> list[dict]:
    """Rows of the cache file with an ``identity_key``, skipping lines a crash or full disk left incomplete."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    rows = []
    for line in runs.jsonl_lines(text):
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("identity_key"), str):
            rows.append(row)
    return rows


def append_cache_rows(path: Path, rows: Iterable[dict], merge: Merge) -> None:
    """Append ``rows`` under a cross-process lock, then compact the file once it passes ``COMPACT_BYTES``.

    ``merge`` folds the file's rows into the latest row per identity, as readers do, so compaction keeps what they see.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_file_lock(path.with_name(path.name + LOCK_SUFFIX), exclusive=True)):
        _end_torn_line(path)
        runs.append_jsonl(path, rows)
        if path.stat().st_size > COMPACT_BYTES:
            _compact(path, merge)


def _end_torn_line(path: Path) -> None:
    """Close a last line an interrupted write left without a newline, so the next row does not join it."""
    try:
        with path.open("rb+") as handle:
            if handle.seek(0, os.SEEK_END) == 0:
                return
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
    except FileNotFoundError:
        return


def _compact(path: Path, merge: Merge) -> None:
    rows = read_cache_rows(path)
    last_seen = {row["identity_key"]: index for index, row in enumerate(rows)}
    merged = sorted(merge(rows).items(), key=lambda item: last_seen.get(item[0], -1))
    lines = [json.dumps(row, ensure_ascii=False) + "\n" for _, row in merged]
    kept: list[str] = []
    size = 0
    for line in reversed(lines):  # the most recently cached postings first
        size += len(line.encode("utf-8"))
        if size > COMPACT_BYTES // 2:
            break
        kept.append(line)
    atomic_write_text(path, "".join(reversed(kept)))
