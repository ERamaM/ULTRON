import errno
from contextlib import contextmanager

import pytest

from ultron.infra import fs


def _no_hard_links(*_args):
    raise OSError(errno.EPERM, "hard links are not supported")


def test_create_falls_back_when_the_filesystem_has_no_hard_links(tmp_path, monkeypatch):
    monkeypatch.setattr(fs.os, "link", _no_hard_links)
    target = tmp_path / "out.bin"
    assert fs.atomic_create_bytes(target, b"a\nb") is True
    assert target.read_bytes() == b"a\nb"
    assert fs.atomic_create_bytes(target, b"other") is False
    assert target.read_bytes() == b"a\nb"
    assert [path.name for path in tmp_path.iterdir()] == ["out.bin"]


def test_fallback_write_failure_removes_the_partial_file(tmp_path, monkeypatch):
    monkeypatch.setattr(fs.os, "link", _no_hard_links)
    monkeypatch.setattr(fs, "_RENAME_IS_EXCLUSIVE", False)

    fdopen = fs.os.fdopen

    @contextmanager
    def partial_write(descriptor, *args, **kwargs):
        with fdopen(descriptor, *args, **kwargs) as handle:
            class Writer:
                def write(self, content):
                    handle.write(content[:1])
                    raise OSError(errno.ENOSPC, "disk full")

            yield Writer()

    monkeypatch.setattr(fs.os, "fdopen", partial_write)
    with pytest.raises(OSError, match="disk full"):
        fs.atomic_create_bytes(tmp_path / "out.bin", b"data")
    assert list(tmp_path.iterdir()) == []


def test_create_preserves_errors_unrelated_to_hard_link_support(tmp_path, monkeypatch):
    def no_space(*_args):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(fs.os, "link", no_space)
    target = tmp_path / "out.bin"

    with pytest.raises(OSError, match="disk full"):
        fs.atomic_create_bytes(target, b"data")
    assert list(tmp_path.iterdir()) == []
