"""Shared filesystem helpers: atomic file replacement and platform-safe link checks."""

from __future__ import annotations

import errno
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path

_UNSUPPORTED_LINK_ERRORS = {errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV}
_UNSUPPORTED_LINK_WINERRORS = {1, 50}  # ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED
_RENAME_IS_EXCLUSIVE = os.name == "nt"


def is_link(path: Path) -> bool:
    """Return True if ``path`` is a symbolic link or a Windows directory junction."""
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def atomic_write_bytes(path: Path, content: bytes) -> None:
    """Atomically write ``content`` bytes to ``path``, cleaning up the temp file on failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text with LF newlines to ``path``."""
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_create_bytes(path: Path, content: bytes) -> bool:
    """Create a private file without replacing an existing entry.

    Publish the completed file with a hard link or, on Windows, an exclusive rename.
    On other filesystems without hard links, write to an exclusively created target.
    """
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
        return _publish_new_file(temporary, path, content)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _publish_new_file(temporary: str, path: Path, content: bytes) -> bool:
    try:
        os.link(temporary, path)
    except FileExistsError:
        return False
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED_LINK_ERRORS and getattr(exc, "winerror", None) not in _UNSUPPORTED_LINK_WINERRORS:
            raise
        if not _RENAME_IS_EXCLUSIVE:
            return _exclusive_create(path, content)
        try:
            os.rename(temporary, path)
        except FileExistsError:
            return False
    return True


def _exclusive_create(path: Path, content: bytes) -> bool:
    """Create ``path`` only if it does not exist and write ``content``; a failed write removes the partial file."""
    file = None
    try:
        with ExitStack() as stack:
            try:
                file = stack.enter_context(open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)))
            except FileExistsError:
                return False
            file.write(content)
    except BaseException:
        if file is not None:
            path.unlink(missing_ok=True)
        raise
    return True
