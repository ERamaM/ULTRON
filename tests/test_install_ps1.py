"""Exercise Windows bootstrap routing with offline PowerShell stubs."""

import json
import os
import shutil
import subprocess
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
