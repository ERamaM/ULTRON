"""``install.sh`` run as ``curl ... | sh``: the downloaded source must not outlive the script."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SH = shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None, reason="POSIX sh not available")


def _archive(path: Path) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name in ("ULTRON-main/install.py", "ULTRON-main/skill/ultron/SKILL.md"):
            data = b"# synthetic\n"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def _fake_tool(bin_dir: Path, name: str, body: str) -> None:
    tool = bin_dir / name
    tool.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="\n")
    tool.chmod(0o755)


@pytest.mark.parametrize("rc", [0, 3])
@pytest.mark.parametrize("checkout", [False, True])
def test_piped_install_removes_downloaded_source_and_keeps_exit_code(tmp_path, rc, checkout):
    tmp_root = tmp_path / "tmp"
    bin_dir = tmp_path / "bin"
    work = tmp_path / "work"
    for folder in (tmp_root, bin_dir, work):
        folder.mkdir()
    if checkout:
        (work / "skill" / "ultron").mkdir(parents=True)
        (work / "skill" / "ultron" / "SKILL.md").touch()
        (work / "install.py").touch()
    archive = tmp_path / "ultron.tar.gz"
    _archive(archive)
    # curl copies the prepared archive to the -o target; uv proves it ran from the extracted source.
    _fake_tool(bin_dir, "curl", f'while [ "$#" -gt 1 ]; do [ "$1" = -o ] && cp "{archive.as_posix()}" "$2"; '
                                'shift; done')
    # The fake installer drains stdin, as a prompt would: the rest of a piped script must not be consumed.
    _fake_tool(bin_dir, "uv", 'cat >/dev/null; for a in "$@"; do case "$a" in */ULTRON-main/install.py) [ -f "$a" ] && found=1;; esac; done; '
                              '[ "$found" = 1 ] || exit 99; echo ran >&2; '
                              'echo \'{"original_report":true}\'; '
                              f'exit {rc}')
    env = {**os.environ, "HOME": str(tmp_path / "home"), "TMPDIR": tmp_root.as_posix(),
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}
    script = (REPO / "install.sh").read_bytes()
    proc = subprocess.run([SH], input=script, cwd=work, env=env, capture_output=True, timeout=60, check=False)
    assert b"ran" in proc.stderr, proc.stderr
    assert proc.returncode == rc, proc.stderr
    assert json.loads(proc.stdout) == {"original_report": True}
    assert list(tmp_root.iterdir()) == []  # the trap removed the mktemp folder


@pytest.mark.parametrize(("signal_name", "installer_rc"), [("TERM", 7), ("TERM", 127), ("HUP", 7)])
def test_signal_to_launcher_reaches_installer_and_keeps_its_stdin(tmp_path, signal_name, installer_rc):
    src = tmp_path / "src"
    (src / "skill" / "ultron").mkdir(parents=True)
    (src / "install.py").write_text("# synthetic\n", encoding="utf-8")
    (src / "skill" / "ultron" / "SKILL.md").write_text("# synthetic\n", encoding="utf-8")
    (src / "install.sh").write_bytes((REPO / "install.sh").read_bytes())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    out = tmp_path / "out"
    out.mkdir()
    o = out.as_posix()
    # The fake installer records its stdin, then runs ~10 s unless TERM stops it. Its TERM handler finishes
    # after a short delay and exits with its own code (127 included), which the launcher must return instead
    # of the status of its interrupted wait. HUP reaches the installer as TERM.
    _fake_tool(bin_dir, "uv", f'trap \'echo term > "{o}/term"; sleep 0.3; exit {installer_rc}\' TERM\n'
                              f'read line || line=none; echo "$line" > "{o}/stdin"; touch "{o}/started"\n'
                              f'i=0; while [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done; touch "{o}/finished"')
    # The signal goes to the launcher PID only (not the process group), from inside sh so it also works with
    # an MSYS sh on Windows.
    driver = (
        'echo hello | sh ./install.sh & pid=$!\n'
        f'i=0; while [ ! -f "{o}/started" ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done\n'
        f'kill -{signal_name} "$pid"; wait "$pid"; echo "rc=$?"\n'
    )
    env = {**os.environ, "HOME": str(tmp_path / "home"),
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}
    proc = subprocess.run([SH, "-c", driver], cwd=src, env=env, capture_output=True, timeout=60, check=False)
    assert f"rc={installer_rc}".encode() in proc.stdout, (proc.stdout, proc.stderr)
    assert (out / "term").is_file()
    assert not (out / "finished").exists()
    assert (out / "stdin").read_text(encoding="utf-8").strip() == "hello"


@pytest.mark.parametrize("flag", ["--dev", "--de"])
def test_piped_install_refuses_dev_before_downloading(tmp_path, flag):
    bin_dir = tmp_path / "bin"
    work = tmp_path / "work"
    bin_dir.mkdir()
    work.mkdir()
    marker = tmp_path / "downloaded"
    _fake_tool(bin_dir, "curl", f'touch "{marker.as_posix()}"; exit 1')
    _fake_tool(bin_dir, "uv", "exit 99")
    env = {**os.environ, "HOME": str(tmp_path / "home"),
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}
    script = (REPO / "install.sh").read_bytes()
    proc = subprocess.run([SH, "-s", "--", flag], input=script, cwd=work, env=env, capture_output=True, timeout=60,
                          check=False)
    assert proc.returncode == 2, proc.stderr
    report = json.loads(proc.stdout)
    assert report["error"] == "usage" and "--dev" in report["detail"]
    assert not marker.exists()


@pytest.mark.parametrize(
    ("curl", "error", "status"),
    [
        ("exit 22", "bootstrap_failed", 1),
        ('kill -TERM "$PPID"; exit 0', "terminated", 143),
        ('kill -HUP "$PPID"; exit 0', "terminated", 129),
    ],
)
def test_bootstrap_failures_and_signals_emit_one_report_and_stop(tmp_path, curl, error, status):
    tmp_root = tmp_path / "tmp"
    bin_dir = tmp_path / "bin"
    tmp_root.mkdir()
    bin_dir.mkdir()
    _fake_tool(bin_dir, "curl", curl)
    _fake_tool(bin_dir, "tar", "echo 'tar ran after failure' >&2; exit 97")
    _fake_tool(bin_dir, "uv", "echo 'uv ran after failure' >&2; exit 98")
    env = {**os.environ, "HOME": str(tmp_path / "home"), "TMPDIR": tmp_root.as_posix(),
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}
    proc = subprocess.run([SH], input=(REPO / "install.sh").read_bytes(), cwd=tmp_path, env=env,
                          capture_output=True, timeout=60, check=False)
    assert proc.returncode == status, (proc.stdout, proc.stderr)
    report = json.loads(proc.stdout)
    assert report["error"] == error and report["detail"]
    assert b"ran after failure" not in proc.stderr
    assert list(tmp_root.iterdir()) == []


def test_bad_archive_reports_bootstrap_error(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_tool(bin_dir, "curl", 'while [ "$#" -gt 1 ]; do [ "$1" = -o ] && echo invalid > "$2"; shift; done')
    _fake_tool(bin_dir, "uv", "exit 98")
    env = {**os.environ, "HOME": str(tmp_path / "home"),
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}
    proc = subprocess.run([SH], input=(REPO / "install.sh").read_bytes(), cwd=tmp_path, env=env,
                          capture_output=True, timeout=60, check=False)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout) == {
        "error": "bootstrap_failed", "detail": "Could not unpack the ULTRON archive.",
    }


def test_uv_failure_before_install_py_emits_json(tmp_path):
    source = tmp_path / "checkout"
    skill = source / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (source / "install.py").touch()
    shutil.copyfile(REPO / "install.sh", source / "install.sh")
    bin_dir = tmp_path / "bin"
    temp = tmp_path / "temp"
    bin_dir.mkdir()
    temp.mkdir()
    _fake_tool(bin_dir, "uv", "echo 'synthetic uv failure' >&2; exit 31")
    env = {**os.environ, "HOME": str(tmp_path / "home"), "TMPDIR": temp.as_posix(), "UV_OFFLINE": "1",
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}

    result = subprocess.run([SH, "./install.sh", "--dry-run"], cwd=source, env=env, capture_output=True,
                            timeout=30, check=False)

    assert result.returncode == 31
    assert b"synthetic uv failure" in result.stderr
    assert json.loads(result.stdout)["error"] == "bootstrap_failed"
    assert list(temp.iterdir()) == []
