"""``install.sh`` run as ``curl ... | sh``: the downloaded source must not outlive the script."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _test_shell() -> str | None:
    shell = shutil.which("sh")
    if os.name == "nt" and shell:
        path = Path(shell)
        native = path.parent.parent / "usr" / "bin" / path.name
        # The Git for Windows bin/sh launcher prepends its real tools ahead of the fixture stubs.
        if path.parent.name.casefold() == "bin" and native.is_file():
            return str(native)
    return shell


SH = _test_shell()
pytestmark = pytest.mark.skipif(SH is None, reason="POSIX sh not available")


def _offline_env(bin_dir: Path, home: Path, **overrides: str) -> dict[str, str]:
    env = {**os.environ, "HOME": str(home), "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")]),
           "ULTRON_REPO": "offline-fixture-invalid://ultron", "UV_OFFLINE": "1", **overrides}
    assert (bin_dir / "uv").is_file()
    # Resolve each stub in the same shell used for the bootstrap. -ef also accepts the MSYS spelling
    # of a Windows path. A missing or shadowed stub fails before any installer script can run.
    probe = """
for stub do
    command_path=$(command -v "${stub##*/}") || exit 1
    [ "$command_path" -ef "$stub" ] || exit 1
done
"""
    stubs = sorted(stub.as_posix() for stub in bin_dir.iterdir())
    proc = subprocess.run([SH, "-c", probe, "check-stubs", *stubs], env=env, capture_output=True,
                          timeout=15, check=False)
    assert proc.returncode == 0, ("offline tool stubs are missing or shadowed", proc.stdout, proc.stderr)
    return env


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
    _fake_tool(bin_dir, "uv", 'if [ "$7" = -I ]; then exit 0; fi; cat >/dev/null; for a in "$@"; do case "$a" in */ULTRON-main/install.py) [ -f "$a" ] && found=1;; esac; done; '
                              '[ "$found" = 1 ] || exit 99; echo ran >&2; '
                              'echo \'{"original_report":true}\'; '
                              f'exit {rc}')
    env = _offline_env(bin_dir, tmp_path / "home", TMPDIR=tmp_root.as_posix())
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
        'echo hello | "$1" ./install.sh & pid=$!\n'
        f'i=0; while [ ! -f "{o}/started" ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done\n'
        f'kill -{signal_name} "$pid"; wait "$pid"; echo "rc=$?"\n'
    )
    env = _offline_env(bin_dir, tmp_path / "home")
    proc = subprocess.run([SH, "-c", driver, "signal-driver", SH], cwd=src, env=env, capture_output=True,
                          timeout=60, check=False)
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
    env = _offline_env(bin_dir, tmp_path / "home")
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
    env = _offline_env(bin_dir, tmp_path / "home", TMPDIR=tmp_root.as_posix())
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
    env = _offline_env(bin_dir, tmp_path / "home")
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
    env = _offline_env(bin_dir, tmp_path / "home", TMPDIR=temp.as_posix())

    result = subprocess.run([SH, "./install.sh", "--dry-run"], cwd=source, env=env, capture_output=True,
                            timeout=30, check=False)

    assert result.returncode == 31
    assert b"synthetic uv failure" in result.stderr
    assert json.loads(result.stdout)["error"] == "bootstrap_failed"
    assert list(temp.iterdir()) == []


@pytest.mark.parametrize("rc", [0, 29])
@pytest.mark.parametrize("report", ["", "not a report", '{}\n{}', "[]", '{"number": NaN}'])
def test_local_installer_invalid_report_falls_back_to_one_object(tmp_path, rc, report):
    source = tmp_path / "checkout"
    skill = source / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (source / "install.py").touch()
    shutil.copyfile(REPO / "install.sh", source / "install.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "calls"
    _fake_tool(bin_dir, "uv", 'if [ "$7" = -I ]; then exec "$ULTRON_TEST_PYTHON" "$7" "$8" "$9"; fi\n'
                              f'echo installer >> "{marker.as_posix()}"; printf "%s" "$ULTRON_TEST_REPORT"; '
                              f'echo synthetic diagnostic >&2; exit {rc}')
    env = _offline_env(bin_dir, tmp_path / "home", ULTRON_TEST_REPORT=report,
                       ULTRON_TEST_PYTHON=Path(sys.executable).as_posix())

    result = subprocess.run([SH, "./install.sh"], cwd=source, env=env, capture_output=True,
                            timeout=30, check=False)

    assert result.returncode == (rc or 1)
    assert b"synthetic diagnostic" in result.stderr
    assert json.loads(result.stdout)["error"] == "bootstrap_failed"
    assert marker.read_text(encoding="utf-8").splitlines() == ["installer"]


def test_local_installer_works_without_home(tmp_path):
    source = tmp_path / "checkout"
    skill = source / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (source / "install.py").touch()
    shutil.copyfile(REPO / "install.sh", source / "install.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_tool(bin_dir, "uv", 'if [ "$7" = -I ]; then exec "$ULTRON_TEST_PYTHON" "$7" "$8" "$9"; fi\n'
                              'printf "%s\\n" \'{"installed":true}\'')
    env = _offline_env(bin_dir, tmp_path / "home", ULTRON_TEST_PYTHON=Path(sys.executable).as_posix())

    result = subprocess.run([SH, "-c", 'unset HOME; exec "$1" ./install.sh', "no-home", SH],
                            cwd=source, env=env, capture_output=True, timeout=30, check=False)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert json.loads(result.stdout) == {"installed": True}
