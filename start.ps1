[CmdletBinding()]
param(
    [string]$BindHost = "127.0.0.1",

    [ValidateRange(1, 65535)]
    [int]$Port = 4000,

    [switch]$SkipValidation
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
. (Join-Path $Root "scripts\common.ps1")

$ConfigPath = Join-Path $Root "config.yaml"
$VenvDir = Join-Path $Root ".venv"
$Python = Join-Path $VenvDir "Scripts\python.exe"
$Litellm = Join-Path $VenvDir "Scripts\litellm.exe"
$Validator = Join-Path $Root "scripts\validate_config.py"
$EnvFile = Join-Path $Root ".env"

if (-not (Test-Path -LiteralPath $ConfigPath)) {
    Write-Host "ERROR: config.yaml not found in $Root" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path -LiteralPath $Litellm) -or -not (Test-Path -LiteralPath $Python)) {
    Write-Host "ERROR: Project virtual environment is missing or incomplete: $VenvDir" -ForegroundColor Red
    Write-Host "Run .\setup.ps1 (or recreate it with python -m venv .venv and pip install -r requirements.txt)."
    exit 1
}

Import-DotEnvFile -Path $EnvFile

$missing = @()
if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable("LITELLM_MASTER_KEY", "Process"))) {
    $missing += "LITELLM_MASTER_KEY"
}

if ($missing.Count -gt 0) {
    Write-Host ("ERROR: Missing required environment variable(s): {0}" -f ($missing -join ", ")) -ForegroundColor Red
    Write-Host "Create a .env file from the template and fill in real values:"
    Write-Host "  Copy-Item .env.example .env"
    Write-Host "  notepad .env"
    exit 1
}

$geminiKey = [Environment]::GetEnvironmentVariable("GEMINI_API_KEY", "Process")
$geminiUnconfigured = [string]::IsNullOrWhiteSpace($geminiKey) -or ($geminiKey -match 'replace-with|change-me|your-gemini')

# Refuse to start if the port is already taken. LiteLLM silently switches to a
# random port when --port 4000 is busy, leaving clients pointed at an old instance.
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
    Write-Host "Stop existing project gateways with .\stop.ps1, or pick another port with -Port."
    exit 1
}

Set-Utf8PythonEnvironment

Push-Location -LiteralPath $Root
try {
    if (-not $SkipValidation) {
        Write-Host "Validating config.yaml ..."
        $previousEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $Python $Validator --config $ConfigPath
        $validationExit = $LASTEXITCODE
        $ErrorActionPreference = $previousEap
        if ($validationExit -ne 0) {
            Write-Host "ERROR: Config validation failed (exit code $validationExit)." -ForegroundColor Red
            exit $validationExit
        }
    }

    if ($geminiUnconfigured) {
        # Keep LiteLLM's Gemini deployments valid so the router can fail over to
        # the local Ollama model instead of refusing to start or calling out
        # with an empty key.
        $env:GEMINI_API_KEY = "local-fallback-only"
        Write-Host "WARNING: GEMINI_API_KEY is not configured (missing or placeholder)." -ForegroundColor Yellow
        Write-Host "         Gemini free-tier models will fall back to local Ollama 'free-chat-local'." -ForegroundColor Yellow
        Write-Host "         Set a real GEMINI_API_KEY in .env to use Gemini; see README.md." -ForegroundColor Yellow
        Write-Host ""
    }

    Write-Host ""
    Write-Host "Starting AI Gateway"
    Write-Host ("  Base URL : http://{0}:{1}/v1" -f $BindHost, $Port)
    if ($geminiUnconfigured) {
        Write-Host "  Models   : free-chat (Gemini primary -> local fallback), free-chat-backup, free-chat-local (local Ollama)"
    }
    else {
        Write-Host "  Models   : free-chat (Gemini primary), free-chat-backup (Gemini free fallback), free-chat-local (local Ollama fallback)"
    }
    Write-Host "  API key  : the value of LITELLM_MASTER_KEY"
    Write-Host ("  Health   : http://{0}:{1}/health/liveliness" -f $BindHost, $Port)
    Write-Host "  Web UI   : run .\start-webui.ps1 in another terminal"
    Write-Host "Press Ctrl+C to stop."
    Write-Host ""

    $previousEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Litellm --config $ConfigPath --host $BindHost --port $Port
    $serverExit = $LASTEXITCODE
    $ErrorActionPreference = $previousEap
    exit $serverExit
}
finally {
    Pop-Location
}
