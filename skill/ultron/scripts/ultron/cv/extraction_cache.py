"""Private, bounded cache for typed CV inspection results."""

import json
import os
import re
import sqlite3
from collections import OrderedDict
from collections.abc import Callable
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Lock

from ultron.infra import fs, home
from ultron.infra.file_lock import open_file_lock

_SCHEMA = 1
_MAX_BYTES = 512 * 1024
_DISK_ENTRIES = 32
_MEMORY_ENTRIES = 16
_ENTRY_NAME = re.compile(r"[0-9a-f]{24}\.json")
_Key = tuple[Path, str, str, int]
_memory: OrderedDict[_Key, bytes] = OrderedDict()
_mutex = Lock()


def _remember(key: _Key, raw: bytes) -> None:
    with _mutex:
        _memory[key] = raw
        _memory.move_to_end(key)
        if len(_memory) > _MEMORY_ENTRIES:
            _memory.popitem(last=False)


def _cached(key: _Key) -> bytes | None:
    with _mutex:
        raw = _memory.get(key)
        if raw is not None:
            _memory.move_to_end(key)
        return raw


def _regular(path: Path) -> bool:
    return not fs.is_link(path) and (not path.exists() or path.is_file())


def _private_directory(folder: Path) -> bool:
    if any(fs.is_link(path) for path in (folder, *folder.parents)):
        return False
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        stats = folder.stat()
        return stats.st_uid == os.geteuid() and stats.st_mode & 0o077 == 0
    return True


def _load[T](raw: bytes | None, key: _Key, decode: Callable[[object], T]) -> T | None:
    if not raw or len(raw) > _MAX_BYTES:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        if (data.get("sha256"), data.get("file_type"), data.get("schema")) != key[1:]:
            return None
        return decode(data.get("inspection"))
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


def _read(path: Path) -> bytes | None:
    if not _regular(path):
        return None
    try:
        with path.open("rb") as stream:
            return stream.read(_MAX_BYTES + 1)
    except OSError:
        return None


def _prune(folder: Path) -> None:
    entries = [(p.stat().st_mtime_ns, p) for p in folder.iterdir()
               if _ENTRY_NAME.fullmatch(p.name) and _regular(p) and p.is_file()]
    for _, old in sorted(entries)[:-_DISK_ENTRIES]:
        old.unlink(missing_ok=True)


def _populate[T](
    key: _Key, target: Path | None, parse: Callable[[], object], decode: Callable[[object], T],
) -> T:
    data = parse()
    value = decode(data)
    packed = json.dumps({"sha256": key[1], "file_type": key[2], "schema": key[3], "inspection": data},
                        separators=(",", ":"))
    raw = packed.encode("utf-8")
    if len(raw) <= _MAX_BYTES:
        _remember(key, raw)
        if target is not None:
            try:
                if _regular(target) and _private_directory(target.parent):
                    fs.atomic_write_text(target, packed)
                    _prune(target.parent)
            except OSError:
                pass  # The parsed source remains usable without optional disk persistence.
    return value


def inspect_cached[T](
    content: bytes, file_type: str, parse: Callable[[], object], decode: Callable[[object], T],
) -> T:
    """Reuse a successful inspection by file content, parser version and local home."""
    key = (home.home_path(), sha256(content).hexdigest(), file_type, _SCHEMA)
    found = _load(_cached(key), key, decode)
    if found is not None:
        return found
    folder = key[0] / "cv" / "cache"
    target = folder / (key[1][:24] + ".json")
    lock_path = folder / (".extract-" + key[1][0] + ".lock")
    try:
        if not _private_directory(folder) or not _regular(lock_path):
            return _populate(key, None, parse, decode)
        lease = open_file_lock(lock_path, exclusive=True, timeout=25)
    except (OSError, sqlite3.Error):
        return _populate(key, None, parse, decode)
    with closing(lease):
        raw = _read(target)
        found = _load(raw, key, decode)
        if found is not None and raw is not None:
            _remember(key, raw)
            return found
        return _populate(key, target, parse, decode)
