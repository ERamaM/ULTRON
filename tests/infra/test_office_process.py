"""Exercise process ownership using synthetic commands and a modeled POSIX timeout."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from types import SimpleNamespace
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



@pytest.fixture
def windows_api(monkeypatch):
    kernel = Mock()
    kernel.CreateJobObjectW.return_value = 10
    kernel.OpenProcess.return_value = 20
    clock = SimpleNamespace(now=10.0)

    def advance(seconds):
        clock.now += seconds

    monkeypatch.setattr(office_process.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(office_process.time, "sleep", advance)
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda number: OSError(number, "mocked Win32 failure"), raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    return kernel, clock


def _account(kernel, states):
    active = iter(states)

    def observe(_job, _kind, buffer, _size, _returned):
        record = ctypes.cast(buffer, ctypes.POINTER(office_process._JobAccounting)).contents
        record.active_processes = next(active)
        return True

    kernel.QueryInformationJobObject.side_effect = observe


def test_windows_waits_for_the_owned_tree_after_the_worker_exits(monkeypatch, windows_api):
    kernel, clock = windows_api
    _account(kernel, [1, 0])
    worker = Mock(pid=313)
    worker.wait.return_value = 7

    def send(payload):
        kernel.AssignProcessToJobObject.assert_called_once_with(10, 20)
        assert payload == b"313\n"

    worker.stdin.write.side_effect = send
    spawn = Mock(return_value=worker)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    assert office_process._run_windows(["office"], {}, 1.0) == 7

    limits = kernel.SetInformationJobObject.call_args.args
    assert limits[1] == office_process._JOB_EXTENDED_LIMITS
    flags = ctypes.cast(limits[2], ctypes.POINTER(office_process._ExtendedLimits)).contents.basic.flags
    assert flags == office_process._KILL_ON_JOB_CLOSE
    assert spawn.call_args.args[0][-1] == "office"
    assert clock.now > 10
    kernel.TerminateJobObject.assert_not_called()
    assert kernel.CloseHandle.call_args_list == [call(20), call(10)]


def test_windows_terminates_only_the_job_when_a_descendant_exceeds_timeout(monkeypatch, windows_api):
    kernel, clock = windows_api
    _account(kernel, [1, 0])
    worker = Mock(pid=313)

    def wait(**_kwargs):
        clock.now = 10.1
        return 0

    worker.wait.side_effect = wait
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=worker))
    with pytest.raises(subprocess.TimeoutExpired):
        office_process._run_windows(["office"], {}, 0.1)
    kernel.TerminateJobObject.assert_called_once_with(10, 1)
    worker.kill.assert_not_called()
    assert kernel.CloseHandle.call_args_list == [call(20), call(10)]


@pytest.mark.parametrize(("failed_call", "closed"), [
    ("CreateJobObjectW", []),
    ("SetInformationJobObject", [call(10)]),
    ("OpenProcess", [call(10)]),
    ("AssignProcessToJobObject", [call(20), call(10)]),
])
def test_windows_handle_failures_release_the_gate_without_launching_office(monkeypatch, windows_api, failed_call, closed):
    kernel, _clock = windows_api
    getattr(kernel, failed_call).return_value = 0
    worker = Mock(pid=313)
    spawn = Mock(return_value=worker)
    monkeypatch.setattr(subprocess, "Popen", spawn)

    with pytest.raises(OSError, match="mocked Win32 failure"):
        office_process._run_windows(["office"], {}, 1.0)
    worker.stdin.write.assert_not_called()
    assert worker.kill.call_count == spawn.call_count
    assert kernel.CloseHandle.call_args_list == closed
