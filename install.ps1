<#
.SYNOPSIS
Zero-Python bootstrap installer for ULTRON on Windows.

.EXAMPLE
irm https://raw.githubusercontent.com/ERamaM/ULTRON/main/install.ps1 | iex

.EXAMPLE
powershell -ExecutionPolicy Bypass -File .\install.ps1 --project D:\my-project
#>
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $PSNativeCommandUseErrorActionPreference = $false

    function Add-ToolBinsToPath {
        $candidates = @(
            (Join-Path $HOME '.local\bin'),
            (Join-Path $HOME '.cargo\bin')
        )
        foreach ($dir in $candidates) {
            if ((Test-Path -LiteralPath $dir -PathType Container) -and (($env:PATH -split ';') -notcontains $dir)) {
                $env:PATH = "$dir;$env:PATH"
            }
        }
    }

    function Test-UltronSourceDir([string]$Dir) {
        if ([string]::IsNullOrWhiteSpace($Dir)) { return $false }
        return (Test-Path -LiteralPath (Join-Path $Dir 'install.py') -PathType Leaf) -and
               (Test-Path -LiteralPath (Join-Path $Dir 'skill\ultron\SKILL.md') -PathType Leaf)
    }

    function Find-UvExecutable {
        return Get-Command uv -All -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandType -eq 'Application' -and $_.Source -notlike '*\WindowsApps\*' } |
            Select-Object -First 1
    }

    function Find-WorkingPython {
        $probes = @(
            @{ Name = 'py';      Args = @('-3.13') },
            @{ Name = 'py';      Args = @('-3.12') },
            @{ Name = 'py';      Args = @('-3') },
            @{ Name = 'python';  Args = @() },
            @{ Name = 'python3'; Args = @() }
        )
        foreach ($probe in $probes) {
            $cmd = Get-Command $probe.Name -All -ErrorAction SilentlyContinue |
                Where-Object { $_.CommandType -eq 'Application' -and $_.Source -notlike '*\WindowsApps\*' } |
                Select-Object -First 1
            if (-not $cmd) { continue }
            $checkCode = 'import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 12) else 1)'
            try {
                & $cmd.Source @($probe.Args) -c $checkCode *> $null
                if ($LASTEXITCODE -eq 0) {
                    return @{
                        Executable = $cmd.Source
                        ExtraArgs  = $probe.Args
                    }
                }
            } catch {
                continue
            }
        }
        return $null
    }

    function Test-InstallerReport([string]$Report, [string]$Executable, [string[]]$LauncherArgs) {
        if ([string]::IsNullOrWhiteSpace($Report)) { return $false }
        # Match the POSIX bootstrap's file-based JSON validation using the selected runtime.
        $check = @'
import json
import sys
from pathlib import Path

def reject_constant(value):
    raise ValueError(value)

try:
    raw = Path(sys.argv[1]).read_bytes().decode()
    data = json.loads(raw, parse_constant=reject_constant)
except (OSError, ValueError, RecursionError):
    sys.exit(1)
sys.exit(0 if isinstance(data, dict) else 1)
'@
        $reportFile = $null
        try {
            # Explicit encoding avoids PowerShell's native stdin encoding and handle differences.
            $reportFile = [IO.Path]::GetTempFileName()
            [IO.File]::WriteAllText($reportFile, $Report, [Text.UTF8Encoding]::new($false))
            & $Executable @LauncherArgs -I -c $check $reportFile 1>$null 2>$null
            return $LASTEXITCODE -eq 0
        } catch {
            return $false
        } finally {
            if ($reportFile) {
                Remove-Item -LiteralPath $reportFile -Force -ErrorAction SilentlyContinue
            }
        }
    }

    function Ensure-Tls12 {
        try {
            [Net.ServicePointManager]::SecurityProtocol =
                [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        } catch {
            # Older/newer .NET handles TLS defaults transparently.
        }
    }

    function Install-StandaloneUv {
        [Console]::Error.WriteLine('[ultron] Python 3.12+ with venv not found; bootstrapping standalone uv + Python 3.12...')
        Ensure-Tls12
        $uvInstaller = Join-Path ([IO.Path]::GetTempPath()) ("ultron-uv-install-" + [Guid]::NewGuid().ToString("N") + ".ps1")
        try {
            Invoke-WebRequest -UseBasicParsing -Uri 'https://astral.sh/uv/install.ps1' -OutFile $uvInstaller
            $psExe = (Get-Process -Id $PID).Path
            & $psExe -NoProfile -ExecutionPolicy Bypass -File $uvInstaller 1>$null 6>$null
            if ($LASTEXITCODE -ne 0) {
                throw "Standalone uv installer exited with code $LASTEXITCODE."
            }
        } finally {
            Remove-Item -LiteralPath $uvInstaller -Force -ErrorAction SilentlyContinue
        }
        Add-ToolBinsToPath
        $uv = Find-UvExecutable
        if (-not $uv) {
            throw "Standalone uv installation completed, but 'uv' was not found on PATH."
        }
        return $uv
    }


    # The compiled block has a File only when loaded from a script file. Invoke-Expression can
    # inherit the caller's PSCommandPath, which would make an in-memory bootstrap look local.
    $scriptFile = $MyInvocation.MyCommand.ScriptBlock.File
    $scriptDir = if ($scriptFile) { Split-Path -Parent $scriptFile } else { '' }
    $repoUrl = if ($env:ULTRON_REPO) { $env:ULTRON_REPO.TrimEnd('/') } else { 'https://github.com/ERamaM/ULTRON' }
    $ref = if ($env:ULTRON_REF) { $env:ULTRON_REF } else { 'main' }
    $argsToPass = @(foreach ($arg in $args) {
        if ($arg -is [array]) { $arg -join ',' } else { [string]$arg }
    })

    $sourceDir = if (Test-UltronSourceDir $scriptDir) { $scriptDir } else { $null }
    $tempDir = $null
    $savedPath = $env:PATH
    $savedOutputEncoding = $null
    $savedTls = [Net.ServicePointManager]::SecurityProtocol
    $code = 0
    try {
        if (-not $sourceDir -and ('--dev' -cin $argsToPass -or '--de' -cin $argsToPass)) {
            # Editable runtimes and dev links need a source that survives bootstrap cleanup.
            Write-Output '{"error":"usage","detail":"--dev needs a local ULTRON checkout. Run install.ps1 from that checkout."}'
            $code = 2
        } else {
            Add-ToolBinsToPath
            if (-not $sourceDir) {
                Ensure-Tls12
                $tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("ultron-bootstrap-" + [System.Guid]::NewGuid().ToString('N'))
                New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
                $zipPath = Join-Path $tempDir 'ultron.zip'
                $extractDir = Join-Path $tempDir 'src'
                $zipUrl = "$repoUrl/archive/refs/heads/$ref.zip"
                [Console]::Error.WriteLine("[ultron] Downloading ULTRON ($ref) from $repoUrl...")
                Invoke-WebRequest -UseBasicParsing -Uri $zipUrl -OutFile $zipPath
                Expand-Archive -LiteralPath $zipPath -DestinationPath $extractDir -Force
                foreach ($dir in (Get-ChildItem -LiteralPath $extractDir -Directory)) {
                    if (Test-UltronSourceDir $dir.FullName) {
                        $sourceDir = $dir.FullName
                        break
                    }
                }
                if (-not $sourceDir) {
                    throw 'Downloaded archive did not contain install.py and skill\ultron\SKILL.md.'
                }
            }

            $installPy = Join-Path $sourceDir 'install.py'
            # install.py writes UTF-8 even when the host uses a legacy console code page.
            $savedOutputEncoding = [Console]::OutputEncoding
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            $uvCmd = Find-UvExecutable
            if ($uvCmd) {
                $executable = $uvCmd.Source
                $launcherArgs = @('run', '--python', '>=3.12', '--no-project')
            } elseif ($py = Find-WorkingPython) {
                $executable = $py.Executable
                $launcherArgs = $py.ExtraArgs
            } else {
                $uvCmd = Install-StandaloneUv
                $executable = $uvCmd.Source
                $launcherArgs = @('run', '--python', '3.12', '--no-project')
            }
            $report = & $executable @launcherArgs $installPy @argsToPass
            $code = $LASTEXITCODE
            $validatorArgs = if ($uvCmd) { $launcherArgs + @('--offline', 'python') } else { $launcherArgs }
            if (Test-InstallerReport ($report -join [Environment]::NewLine) $executable $validatorArgs) {
                $report
            } else {
                @{ error = 'bootstrap_failed'; detail = "Installer exited with code $code without a valid JSON report." } |
                    ConvertTo-Json -Compress
                if ($code -eq 0) { $code = 1 }
            }
        }
    } catch {
        @{ error = 'bootstrap_failed'; detail = $_.Exception.Message } | ConvertTo-Json -Compress
        $code = 1
    } finally {
        if ($null -ne $savedOutputEncoding) {
            [Console]::OutputEncoding = $savedOutputEncoding
        }
        $env:PATH = $savedPath
        [Net.ServicePointManager]::SecurityProtocol = $savedTls
        if ($tempDir -and (Test-Path -LiteralPath $tempDir)) {
            Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if ($scriptFile) { exit $code }
    $global:LASTEXITCODE = $code
} @args
