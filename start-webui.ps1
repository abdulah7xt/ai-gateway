[CmdletBinding()]
param(
    [string]$BindHost = "127.0.0.1",

    [ValidateRange(1, 65535)]
    [int]$Port = 8080,

    [string]$GatewayUrl = "http://127.0.0.1:4000",

    [switch]$SkipGatewayCheck,

    [switch]$AllowRemote
)

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path -LiteralPath $PSScriptRoot).Path
. (Join-Path $Root "scripts\common.ps1")

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host "ERROR: Project virtual environment is missing: .venv" -ForegroundColor Red
    Write-Host "Run .\setup.ps1 first."
    exit 1
}

Import-DotEnvFile -Path (Join-Path $Root ".env")

if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable("LITELLM_MASTER_KEY", "Process"))) {
    Write-Host "ERROR: LITELLM_MASTER_KEY is not set." -ForegroundColor Red
    Write-Host "Create .env from .env.example and fill in real values, then run .\setup.ps1 or start-webui.ps1 again."
    exit 1
}

$loopbackHosts = @("127.0.0.1", "localhost", "::1")
if ($loopbackHosts -notcontains $BindHost.ToLowerInvariant()) {
    if (-not $AllowRemote) {
        Write-Host "ERROR: The web UI has no login and holds the gateway master key server-side." -ForegroundColor Red
        Write-Host "Keep it bound to 127.0.0.1, or pass -AllowRemote only if you put your own authentication/reverse proxy in front."
        exit 1
    }
    Write-Warning "The web UI is exposed on $BindHost without authentication. Add your own access control."
}

$listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if ($listeners.Count -gt 0) {
    Write-Host "ERROR: Port $Port is already in use." -ForegroundColor Red
    foreach ($listener in $listeners) {
        $ownerPid = $listener.OwningProcess
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerPid" -ErrorAction SilentlyContinue
        $cmd = "(unknown command line)"
        if ($proc -and $proc.CommandLine) {
            $cmd = $proc.CommandLine
        }
        Write-Host ("  PID {0}: {1}" -f $ownerPid, $cmd)
    }
    Write-Host "Stop existing project processes with .\stop.ps1, or pick another port with -Port."
    exit 1
}

if (-not $SkipGatewayCheck) {
    try {
        $healthUrl = $GatewayUrl.TrimEnd("/") + "/health/liveliness"
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 4
        Write-Host ("Gateway reachable at {0} ({1})" -f $GatewayUrl, $health)
    }
    catch {
        Write-Warning ("Gateway does not appear reachable at {0}. Start it with .\start.ps1; the UI will show it as offline until then." -f $GatewayUrl)
    }
}

Set-Utf8PythonEnvironment

Push-Location -LiteralPath $Root
try {
    Write-Host ""
    Write-Host "Starting AI Gateway Web UI"
    Write-Host ("  URL     : http://{0}:{1}" -f $BindHost, $Port)
    Write-Host ("  Gateway : {0}" -f $GatewayUrl)
    Write-Host "  API key : kept server-side (LITELLM_MASTER_KEY is never sent to the browser)"
    Write-Host "Press Ctrl+C to stop."
    Write-Host ""

    $previousEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Python -m webui.app --host $BindHost --port $Port --gateway $GatewayUrl
    $uiExit = $LASTEXITCODE
    $ErrorActionPreference = $previousEap
    exit $uiExit
}
finally {
    Pop-Location
}
