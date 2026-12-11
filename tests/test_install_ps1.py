"""Exercise Windows bootstrap routing with offline PowerShell stubs."""

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(os.name != "nt" or not POWERSHELL, reason="Windows PowerShell required")


@pytest.mark.parametrize("flag", ["--dev", "--de"])
@pytest.mark.parametrize("local", [False, True], ids=["download", "checkout"])
def test_dev_bootstrap_requires_a_persistent_source(tmp_path, flag, local):
    bootstrap = tmp_path / "install.ps1"
    shutil.copyfile(ROOT / "install.ps1", bootstrap)
    if local:
        (tmp_path / "install.py").touch()
        skill = tmp_path / "skill" / "ultron"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").touch()
    wrapper = tmp_path / "wrapper.ps1"
    wrapper.write_text(
        """
function Invoke-WebRequest { throw 'unexpected download from offline fixture' }
function Invoke-TestUv {
    if ($args[6] -eq '-I') { $global:LASTEXITCODE = 0; return }
    @{passed = @($args)} | ConvertTo-Json -Compress
    $global:LASTEXITCODE = 0
}
function Get-Command {
    [pscustomobject]@{CommandType = 'Application'; Source = 'Invoke-TestUv'}
}
& (Join-Path $PSScriptRoot 'install.ps1') """ + flag + " --copy\nexit $LASTEXITCODE\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert "unexpected download from offline fixture" not in result.stderr
    payload = json.loads(result.stdout)
    if local:
        assert result.returncode == 0
        assert payload["passed"][-2:] == [flag, "--copy"]
    else:
        assert result.returncode == 2
        assert payload["error"] == "usage"
        assert "checkout" in payload["detail"]


@pytest.mark.parametrize("route", ["file", "scriptblock"])
def test_powershell_comma_platforms_survive_and_status_is_preserved(tmp_path, route):
    bootstrap = tmp_path / "install.ps1"
    shutil.copyfile(ROOT / "install.ps1", bootstrap)
    skill = tmp_path / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (tmp_path / "install.py").touch()
    actions = {
        "file": "& $bootstrap --platforms claude,codex",
        "scriptblock": "& ([scriptblock]::Create((Get-Content -Raw -LiteralPath $bootstrap))) --platforms claude,codex",
    }
    wrapper = tmp_path / "runner.ps1"
    wrapper.write_text(
        """
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'Continue'
$bootstrap = Join-Path $PSScriptRoot 'install.ps1'
function Invoke-WebRequest { }
function Expand-Archive {
    param([string]$LiteralPath, [string]$DestinationPath, [switch]$Force)
    $source = Join-Path $DestinationPath 'downloaded'
    New-Item -ItemType Directory -Path (Join-Path $source 'skill\\ultron') -Force | Out-Null
    New-Item -ItemType File -Path (Join-Path $source 'install.py') | Out-Null
    New-Item -ItemType File -Path (Join-Path $source 'skill\\ultron\\SKILL.md') | Out-Null
}
function Invoke-TestUv {
    if ($args[6] -eq '-I') { $global:LASTEXITCODE = 0; return }
    @{passed = @($args)} | ConvertTo-Json -Compress
    $global:LASTEXITCODE = 7
}
function Get-Command {
    [pscustomobject]@{CommandType = 'Application'; Source = 'Invoke-TestUv'}
}
""" + actions[route] + """
$code = $LASTEXITCODE
if ($ErrorActionPreference -ne 'Continue' -or $ProgressPreference -ne 'Continue') { exit 98 }
[Console]::Error.WriteLine('caller still running')
exit $code
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 7, (result.stdout, result.stderr)
    assert "caller still running" in result.stderr
    payload = json.loads(result.stdout)
    assert payload["passed"][-2:] == ["--platforms", "claude,codex"]
    install_path = Path(payload["passed"][-3])
    if route == "file":
        assert install_path == tmp_path / "install.py"
    else:
        assert install_path.parent.name == "downloaded"
        assert not install_path.exists()


def test_in_memory_bootstrap_uses_archive_even_in_checkout_and_reports_download_failure(tmp_path):
    bootstrap = tmp_path / "install.ps1"
    shutil.copyfile(ROOT / "install.ps1", bootstrap)
    skill = tmp_path / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (tmp_path / "install.py").touch()
    wrapper = tmp_path / "runner.ps1"
    wrapper.write_text(
        """
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'Continue'
function Invoke-WebRequest { throw 'synthetic download failure' }
function Get-Command { throw 'unexpected runtime probe' }
Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'install.ps1') | Invoke-Expression
$code = $LASTEXITCODE
if ($ErrorActionPreference -ne 'Continue' -or $ProgressPreference -ne 'Continue') { exit 98 }
if (Test-Path function:Add-ToolBinsToPath) { exit 99 }
[Console]::Error.WriteLine('caller still running')
exit $code
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "caller still running" in result.stderr
    assert json.loads(result.stdout) == {"error": "bootstrap_failed", "detail": "synthetic download failure"}


def test_native_uv_failure_before_install_py_emits_json(tmp_path):
    bootstrap = tmp_path / "install.ps1"
    shutil.copyfile(ROOT / "install.ps1", bootstrap)
    skill = tmp_path / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (tmp_path / "install.py").touch()
    (tmp_path / "uv.cmd").write_text("@echo off\necho synthetic uv failure 1>&2\nexit /b 31\n", encoding="ascii")
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "UV_OFFLINE": "1",
           "PATH": os.pathsep.join([str(tmp_path), os.environ.get("PATH", "")])}

    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(bootstrap), "--dry-run"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30, check=False,
    )

    assert result.returncode == 31
    assert "synthetic uv failure" in result.stderr
    assert json.loads(result.stdout)["error"] == "bootstrap_failed"


@pytest.fixture(scope="module")
def native_uv(tmp_path_factory):
    directory = tmp_path_factory.mktemp("native-uv")
    (directory / "stub.cs").write_text(
        """
using System;
using System.Diagnostics;
public static class SyntheticUv {
    public static int Main(string[] args) {
        if (args.Length > 6 && args[6] == "-I") {
            var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("ULTRON_TEST_PYTHON"));
            start.Arguments = "-I -c " + (char)34 + args[8] + (char)34 + " " + (char)34 + args[9] + (char)34;
            start.UseShellExecute = false;
            using (var validator = Process.Start(start)) {
                validator.WaitForExit();
                return validator.ExitCode;
            }
        }
        var report = Convert.FromBase64String(Environment.GetEnvironmentVariable("ULTRON_TEST_REPORT"));
        using (var stream = Console.OpenStandardOutput()) {
            stream.Write(report, 0, report.Length);
        }
        return int.Parse(Environment.GetEnvironmentVariable("ULTRON_TEST_EXIT"));
    }
}
""",
        encoding="ascii",
    )
    command = ("$ErrorActionPreference = 'Stop'; "
               "Add-Type -Path './stub.cs' -OutputAssembly './uv.exe' -OutputType ConsoleApplication")
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        cwd=directory, capture_output=True, timeout=30, check=False,
    )
    executable = directory / "uv.exe"
    assert result.returncode == 0 and executable.is_file(), (result.stdout, result.stderr)
    return executable


@pytest.mark.parametrize("exit_code", [0, 19])
def test_native_uv_utf8_report_survives_a_non_utf8_console_and_restores_it(tmp_path, native_uv, exit_code):
    checkout = tmp_path / "M\u00e1laga \u0141\u00f3d\u017a"
    skill = checkout / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (checkout / "install.py").touch()
    shutil.copyfile(ROOT / "install.ps1", checkout / "install.ps1")
    wrapper = tmp_path / "runner.ps1"
    wrapper.write_text(
        """
[Console]::OutputEncoding = [Text.Encoding]::GetEncoding(1252)
$report = & (Join-Path $PWD 'install.ps1') --dry-run
$code = $LASTEXITCODE
[Console]::Error.WriteLine("console-codepage=$([Console]::OutputEncoding.CodePage)")
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$report
exit $code
""",
        encoding="ascii",
    )
    home = tmp_path / "home"
    home.mkdir()
    report = {"path": str(checkout), "ok": exit_code == 0}
    encoded = base64.b64encode(json.dumps(report, ensure_ascii=False).encode("utf-8") + b"\n").decode("ascii")
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "UV_OFFLINE": "1",
           "ULTRON_TEST_REPORT": encoded, "ULTRON_TEST_EXIT": str(exit_code),
           "ULTRON_TEST_PYTHON": sys.executable,
           "PATH": os.pathsep.join([str(native_uv.parent), os.environ.get("PATH", "")])}

    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)],
        cwd=checkout, env=env, capture_output=True, timeout=30, check=False,
    )

    assert result.returncode == exit_code, (result.stdout, result.stderr)
    assert b"console-codepage=1252" in result.stderr
    assert result.stdout, result.stderr
    assert json.loads(result.stdout) == report


@pytest.mark.parametrize("exit_code", [0, 29])
@pytest.mark.parametrize("report", ["", "not a report", '{}\n{}', "[]", '{"number": NaN}'])
def test_invalid_installer_report_falls_back_to_one_object(tmp_path, exit_code, report):
    bootstrap = tmp_path / "install.ps1"
    shutil.copyfile(ROOT / "install.ps1", bootstrap)
    skill = tmp_path / "skill" / "ultron"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").touch()
    (tmp_path / "install.py").touch()
    wrapper = tmp_path / "runner.ps1"
    wrapper.write_text(
        """
function Invoke-WebRequest { throw 'unexpected download from offline fixture' }
function Invoke-TestUv {
    if ($args[6] -eq '-I') {
        Set-Content -LiteralPath (Join-Path $PSScriptRoot 'report-path') -Value $args[9] -Encoding UTF8
        & $env:ULTRON_TEST_PYTHON -I -c $args[8] $args[9]
        return
    }
    Add-Content -Path (Join-Path $PSScriptRoot 'calls') -Value 'installer'
    [Console]::Error.WriteLine('synthetic diagnostic')
    if ($env:ULTRON_TEST_REPORT) { Write-Output $env:ULTRON_TEST_REPORT }
    $global:LASTEXITCODE = [int]$env:ULTRON_TEST_EXIT
}
function Get-Command {
    [pscustomobject]@{CommandType = 'Application'; Source = 'Invoke-TestUv'}
}
& (Join-Path $PSScriptRoot 'install.ps1')
exit $LASTEXITCODE
""",
        encoding="utf-8",
    )
    env = {**os.environ, "ULTRON_TEST_PYTHON": sys.executable, "ULTRON_TEST_REPORT": report,
           "ULTRON_TEST_EXIT": str(exit_code), "UV_OFFLINE": "1"}

    result = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)],
                            cwd=tmp_path, env=env, capture_output=True, timeout=30, check=False)

    assert result.returncode == (exit_code or 1)
    assert b"synthetic diagnostic" in result.stderr
    assert json.loads(result.stdout)["error"] == "bootstrap_failed"
    assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == ["installer"]
    report_path = tmp_path / "report-path"
    if report:
        assert not Path(report_path.read_text(encoding="utf-8-sig").strip()).exists()
    else:
        assert not report_path.exists()
