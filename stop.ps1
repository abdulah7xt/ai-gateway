[CmdletBinding()]
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$VenvDir = Join-Path $Root ".venv"
$LitellmMarker = Join-Path $VenvDir "Scripts\litellm.exe"
$VenvPythonMarker = Join-Path $VenvDir "Scripts\python.exe"

function Get-GatewayProcesses {
    @(Get-CimInstance Win32_Process | Where-Object {
        $cmd = $_.CommandLine
        if ([string]::IsNullOrWhiteSpace($cmd)) {
            return $false
        }

        if ($cmd.IndexOf($LitellmMarker, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
            return $true
        }

        $isWebUi = ($cmd -match '(?i)-m\s+webui\.app') -or ($cmd -match '(?i)webui[\\/]app\.py')
        if (-not $isWebUi) {
            return $false
        }

        $mentionsProjectPython = $cmd.IndexOf($VenvPythonMarker, [System.StringComparison]::OrdinalIgnoreCase) -ge 0
        $exeInVenv = $false
        if ($_.ExecutablePath) {
            $exeInVenv = $_.ExecutablePath.StartsWith($VenvDir, [System.StringComparison]::OrdinalIgnoreCase)
        }
        return ($mentionsProjectPython -or $exeInVenv)
    })
}

$targets = Get-GatewayProcesses
if ($targets.Count -eq 0) {
    Write-Host "No AI Gateway processes are running from $Root."
    exit 0
}

foreach ($target in $targets) {
    $label = "PID $($target.ProcessId) ($($target.Name))"
    if ($DryRun) {
        Write-Host "[dry run] Would stop $label"
        continue
    }

    try {
        Stop-Process -Id $target.ProcessId -Force -ErrorAction Stop
        Write-Host "Stopped $label"
    }
    catch {
        # Already exited between listing and stopping is fine.
        if (Get-Process -Id $target.ProcessId -ErrorAction SilentlyContinue) {
            Write-Warning ("Could not stop {0}: {1}" -f $label, $_.Exception.Message)
        }
    }
}

if ($DryRun) {
    exit 0
}

Start-Sleep -Milliseconds 500
$remaining = Get-GatewayProcesses
if ($remaining.Count -gt 0) {
    $pids = ($remaining | ForEach-Object { "PID $($_.ProcessId)" }) -join ", "
    Write-Warning "Some AI Gateway processes are still running: $pids"
    exit 1
}

Write-Host "All AI Gateway processes stopped."
