"""Exercise process ownership using synthetic commands and a modeled POSIX timeout."""

from __future__ import annotations

import os
import subprocess
import sys
from unittest.mock import Mock, call

import pytest

from ultron.infra import office_process


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 process containment")
def test_windows_worker_never_launches_the_converter_before_job_attachment(monkeypatch, tmp_path):
    started = tmp_path / "converter-started"
    command = [sys.executable, "-I", "-S", "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()", str(started)]

    def reject(_job, _pid):
        raise OSError("test job attachment failure")

    monkeypatch.setattr(office_process._WindowsJob, "attach", reject)
    with pytest.raises(OSError, match="test job attachment failure"):
        office_process.run_isolated_converter(command, env=os.environ, cwd=tmp_path, timeout=2.0)
    assert not started.exists()


def test_gated_worker_rejects_another_process_id(tmp_path):
    started = tmp_path / "converter-started"
    command = [sys.executable, "-I", "-S", "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()", str(started)]
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", office_process._WINDOWS_WORKER, *command],
        input=b"0\n", timeout=5, check=False,
    )
    assert result.returncode == 1
    assert not started.exists()


@pytest.mark.parametrize("kill_group_fails", [False, True])
def test_posix_starts_a_private_session_and_bounds_the_timeout_cleanup(monkeypatch, kill_group_fails):
    process = Mock(pid=1234, returncode=None)
    timeout = subprocess.TimeoutExpired(["converter"], 0.25)
    process.wait.side_effect = [timeout, None]
    spawn = Mock(return_value=process)
    kill_group = Mock(side_effect=ProcessLookupError if kill_group_fails else None)
    monkeypatch.setattr(office_process.subprocess, "Popen", spawn)
    monkeypatch.setattr(office_process.os, "killpg", kill_group, raising=False)
    monkeypatch.setattr(office_process.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(office_process.time, "monotonic", lambda: 10)

    with pytest.raises(subprocess.TimeoutExpired):
        office_process._run_posix(["converter"], {}, 0.25)

    spawn.assert_called_once_with(["converter"], stdin=subprocess.DEVNULL, start_new_session=True)
    kill_group.assert_called_once_with(1234, 9)
    assert process.kill.call_count == int(kill_group_fails)
    assert process.wait.call_args_list == [call(timeout=0.25), call(timeout=2.0)]
