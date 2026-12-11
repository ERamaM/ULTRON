"""Run an isolated LibreOffice conversion within a bounded process lifetime."""

from __future__ import annotations

import ctypes.wintypes
import os
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

_CLEANUP_SECONDS = 2.0
_POLL_INTERVAL = 0.02
_JOB_BASIC_ACCOUNTING = 1
_JOB_EXTENDED_LIMITS = 9
_KILL_ON_JOB_CLOSE = 0x2000
_PROCESS_SET_QUOTA_AND_TERMINATE = 0x0100 | 0x0001

# -I -S keeps the gate independent of user site hooks and environment Python paths.
_WINDOWS_WORKER = """
import os
import subprocess
import sys

if sys.stdin.buffer.readline().strip() != str(os.getpid()).encode("ascii"):
    raise SystemExit(1)
raise SystemExit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))
"""

# Stdout is a private status channel. The converter inherits stderr on both
# output descriptors, so a descendant retaining either keeps that pipe open.
_POSIX_WORKER = """
import os
import subprocess
import sys

status = subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=2, stderr=2)
os.write(1, str(status).encode("ascii"))
"""


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
        ("flags", ctypes.wintypes.DWORD), ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
        ("active_process_limit", ctypes.wintypes.DWORD), ("affinity", ctypes.c_size_t),
        ("priority_class", ctypes.wintypes.DWORD), ("scheduling_class", ctypes.wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io_counters", ctypes.c_ulonglong * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class _JobAccounting(ctypes.Structure):
    _fields_ = [
        ("user_time", ctypes.c_longlong), ("kernel_time", ctypes.c_longlong),
        ("period_user_time", ctypes.c_longlong), ("period_kernel_time", ctypes.c_longlong),
        ("page_faults", ctypes.wintypes.DWORD), ("total_processes", ctypes.wintypes.DWORD),
        ("active_processes", ctypes.wintypes.DWORD), ("terminated_processes", ctypes.wintypes.DWORD),
    ]


def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.c_void_p
    handle, dword, boolean = ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL
    definitions = (
        ("CreateJobObjectW", (pointer, ctypes.wintypes.LPCWSTR), handle),
        ("SetInformationJobObject", (handle, ctypes.c_int, pointer, dword), boolean),
        ("QueryInformationJobObject", (handle, ctypes.c_int, pointer, dword, pointer), boolean),
        ("OpenProcess", (dword, boolean, dword), handle),
        ("AssignProcessToJobObject", (handle, handle), boolean),
        ("TerminateJobObject", (handle, ctypes.wintypes.UINT), boolean),
        ("CloseHandle", (handle,), boolean),
    )
    for name, argument_types, result_type in definitions:
        function = getattr(kernel, name)
        function.argtypes = argument_types
        function.restype = result_type
    return kernel


class _WindowsJob:
    """An unnamed, non-inheritable Job Object with no process breakaway."""

    def __init__(self) -> None:
        self.api = _kernel32()
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = _KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(
            self.handle, _JOB_EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits),
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def attach(self, pid: int) -> None:
        """Attach the gated worker while its creator still holds its process handle."""
        process = self.api.OpenProcess(_PROCESS_SET_QUOTA_AND_TERMINATE, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.api.CloseHandle(process)

    def wait_empty(self, deadline: float) -> bool:
        """Wait for all processes in this job to exit before its private files are removed."""
        accounting = _JobAccounting()
        while True:
            if not self.api.QueryInformationJobObject(
                self.handle, _JOB_BASIC_ACCOUNTING, ctypes.byref(accounting), ctypes.sizeof(accounting), None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if not accounting.active_processes:
                return True
            if (remaining := deadline - time.monotonic()) <= 0:
                return False
            time.sleep(min(_POLL_INTERVAL, remaining))

    def stop(self, deadline: float) -> None:
        """Terminate only this job and give its processes bounded time to release their files."""
        if self.api.TerminateJobObject(self.handle, 1):
            self.wait_empty(deadline)

    def close(self) -> None:
        """Release the job, terminating any remaining member through kill-on-close."""
        self.api.CloseHandle(self.handle)


def _wait_for_cleanup(process: subprocess.Popen, deadline: float) -> None:
    with suppress(OSError, subprocess.TimeoutExpired):
        process.wait(timeout=max(0.0, deadline - time.monotonic()))


def _run_windows(command: list[str], options: dict, timeout: float) -> int:
    deadline = time.monotonic() + timeout
    job = _WindowsJob()
    worker = None
    attached = drained = False
    try:
        # A Windows venv executable may launch another Python before reading stdin. Use the actual
        # interpreter and let the gate verify it is the exact process that was attached to the job.
        interpreter = getattr(sys, "_base_executable", sys.executable)
        worker = subprocess.Popen(
            [interpreter, "-I", "-S", "-c", _WINDOWS_WORKER, *command],
            stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW, **options,
        )
        job.attach(worker.pid)
        attached = True
        if deadline <= time.monotonic():
            raise subprocess.TimeoutExpired(command, timeout)
        assert worker.stdin is not None
        worker.stdin.write(f"{worker.pid}\n".encode("ascii"))
        worker.stdin.close()
        result = worker.wait(timeout=max(0.0, deadline - time.monotonic()))
        drained = job.wait_empty(deadline)
        if not drained:
            raise subprocess.TimeoutExpired(command, timeout)
        return result
    finally:
        cleanup = time.monotonic() + _CLEANUP_SECONDS
        try:
            if worker is not None:
                if worker.stdin is not None:
                    with suppress(OSError):
                        worker.stdin.close()
                with suppress(OSError):
                    if attached and not drained:
                        job.stop(cleanup)
                    elif not attached:
                        worker.kill()
        finally:
            job.close()
            if worker is not None:
                _wait_for_cleanup(worker, cleanup)


def _read_posix_status(
    worker: subprocess.Popen, command: list[str], deadline: float, timeout: float,
) -> int:
    status = bytearray()
    with selectors.DefaultSelector() as channels:
        channels.register(worker.stdout, selectors.EVENT_READ, True)
        channels.register(worker.stderr, selectors.EVENT_READ, False)
        while channels.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            for stream, _ in channels.select(remaining):
                data = os.read(stream.fd, 16 if stream.data else 65536)
                if not data:
                    channels.unregister(stream.fileobj)
                elif stream.data:
                    status.extend(data)
                    if len(status) > 16:
                        raise OSError("Invalid converter status")
    try:
        return int(status)
    except ValueError as error:
        raise OSError("Missing or invalid converter status") from error


def _stop_posix_worker(worker: subprocess.Popen) -> None:
    # The supervisor is still our unreaped child. Its PID anchors the group
    # identity even after it has exited and closed its pipes.
    try:
        os.killpg(worker.pid, signal.SIGKILL)
    except ProcessLookupError:
        # No process in the conversion group remains signalable.
        pass
    except OSError:
        with suppress(OSError):
            worker.kill()
    finally:
        _wait_for_cleanup(worker, time.monotonic() + _CLEANUP_SECONDS)


def _run_posix(command: list[str], options: dict, timeout: float) -> int:
    # A host that handles SIGCHLD may reap the supervisor outside this call.
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise OSError("POSIX converter requires the default child exit handler")
    deadline = time.monotonic() + timeout
    worker = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", _POSIX_WORKER, *command],
        **{**options, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
           "stderr": subprocess.PIPE, "start_new_session": True},
    )
    assert worker.stdout is not None and worker.stderr is not None
    with worker.stdout, worker.stderr:
        try:
            return _read_posix_status(worker, command, deadline, timeout)
        finally:
            _stop_posix_worker(worker)


def run_isolated_converter(
    command: list[str], *, env: Mapping[str, str], cwd: Path, timeout: float,
) -> int:
    """Run LibreOffice from a private profile directory and stop its owned subprocesses on timeout."""
    options = {"env": env, "cwd": cwd, "shell": False, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        return _run_windows(command, options, timeout)
    return _run_posix(command, options, timeout)
