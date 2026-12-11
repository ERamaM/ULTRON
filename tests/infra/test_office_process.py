"""Exercise process ownership using synthetic commands and platform-specific lifecycle checks."""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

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


@pytest.mark.parametrize("kill_group_failure", [None, ProcessLookupError, PermissionError])
def test_posix_signals_the_private_group_before_reaping(monkeypatch, kill_group_failure):
    worker = MagicMock(pid=1234)
    lifecycle = Mock()
    lifecycle.attach_mock(worker.wait, "wait")
    lifecycle.attach_mock(worker.kill, "kill")
    group = Mock(side_effect=kill_group_failure)
    lifecycle.attach_mock(group, "killpg")
    read_status = Mock(side_effect=subprocess.TimeoutExpired(["converter"], 0.25))
    spawn = Mock(return_value=worker)
    monkeypatch.setattr(office_process.subprocess, "Popen", spawn)
    monkeypatch.setattr(office_process, "_read_posix_status", read_status)
    monkeypatch.setattr(office_process.os, "killpg", group, raising=False)
    monkeypatch.setattr(office_process.signal, "SIGCHLD", 17, raising=False)
    monkeypatch.setattr(office_process.signal, "getsignal", lambda _: office_process.signal.SIG_DFL)
    monkeypatch.setattr(office_process.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(office_process.time, "monotonic", lambda: 10)

    with pytest.raises(subprocess.TimeoutExpired):
        office_process._run_posix(["converter"], {}, 0.25)

    spawn.assert_called_once_with(
        [sys.executable, "-I", "-S", "-c", office_process._POSIX_WORKER, "converter"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    )
    read_status.assert_called_once_with(worker, ["converter"], 10.25, 0.25)
    expected = [call.killpg(1234, 9)]
    if kill_group_failure is PermissionError:
        expected.append(call.kill())
    assert lifecycle.mock_calls == [*expected, call.wait(timeout=2.0)]
    worker.stdout.__exit__.assert_called_once()
    worker.stderr.__exit__.assert_called_once()


@pytest.mark.parametrize("handler", [None, "ignore"])
def test_posix_does_not_spawn_when_the_host_could_reap_its_worker(monkeypatch, handler):
    spawn = Mock()
    monkeypatch.setattr(office_process.subprocess, "Popen", spawn)
    monkeypatch.setattr(office_process.signal, "SIGCHLD", 17, raising=False)
    disposition = office_process.signal.SIG_IGN if handler else None
    monkeypatch.setattr(office_process.signal, "getsignal", lambda _: disposition)

    with pytest.raises(OSError, match="requires the default child exit handler"):
        office_process._run_posix(["converter"], {}, 1.0)

    spawn.assert_not_called()


_POSIX_LAUNCHER = """
import os
import subprocess
import sys

os.write(2, b"x" * 262144)
subprocess.Popen([sys.executable, "-I", "-S", "-c", sys.argv[1], *sys.argv[2:-1]])
raise SystemExit(int(sys.argv[-1]))
"""
_POSIX_CHILD = """
import os
import pathlib
import sys
import time

folder = pathlib.Path(sys.argv[1])
(folder / "started").write_text(str(time.monotonic()))
for descriptor in sys.argv[2]:
    os.close(int(descriptor))
time.sleep(float(sys.argv[3]))
(folder / "finished").touch()
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
@pytest.mark.parametrize("closed_descriptor", ["1", "2"])
def test_posix_drains_output_and_waits_for_a_descendant_after_launcher_exit(tmp_path, closed_descriptor):
    command = [
        sys.executable, "-I", "-S", "-c", _POSIX_LAUNCHER, _POSIX_CHILD, str(tmp_path), closed_descriptor, "0.15", "7",
    ]

    assert office_process.run_isolated_converter(command, env=os.environ, cwd=tmp_path, timeout=5) == 7
    assert (tmp_path / "finished").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
@pytest.mark.parametrize("closed_descriptors", ["", "12"])
def test_posix_stops_a_descendant_even_after_launcher_exit(tmp_path, closed_descriptors):
    command = [
        sys.executable, "-I", "-S", "-c", _POSIX_LAUNCHER, _POSIX_CHILD, str(tmp_path), closed_descriptors, "1.5", "0",
    ]
    if not closed_descriptors:
        with pytest.raises(subprocess.TimeoutExpired):
            office_process.run_isolated_converter(command, env=os.environ, cwd=tmp_path, timeout=1.0)
    else:
        assert office_process.run_isolated_converter(command, env=os.environ, cwd=tmp_path, timeout=1.0) == 0

    started = float((tmp_path / "started").read_text())
    time.sleep(max(0, started + 1.8 - time.monotonic()))
    assert not (tmp_path / "finished").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_posix_preserves_the_signal_that_terminated_the_converter(tmp_path):
    command = [sys.executable, "-I", "-S", "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"]

    assert office_process.run_isolated_converter(command, env=os.environ, cwd=tmp_path, timeout=5) == -signal.SIGTERM


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_posix_reports_failure_to_start_the_converter(tmp_path):
    with pytest.raises(OSError, match="Missing or invalid converter status"):
        office_process.run_isolated_converter([str(tmp_path / "missing")], env=os.environ, cwd=tmp_path, timeout=5)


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
