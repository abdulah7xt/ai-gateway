[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$VenvDir = Join-Path $Root ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

Push-Location -LiteralPath $Root
try {
    $systemPython = Get-Command python -ErrorAction SilentlyContinue
    if (-not $systemPython) {
        Write-Host "ERROR: Python was not found on PATH. Install Python 3.12 and re-run .\setup.ps1." -ForegroundColor Red
        exit 1
    }

    if (-not (Test-Path -LiteralPath $VenvPython)) {
        Write-Host "Creating virtual environment in .venv ..."
        & python -m venv $VenvDir
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPython)) {
            Write-Host "ERROR: Could not create the virtual environment." -ForegroundColor Red
            exit 1
        }
    }
    else {
        Write-Host "Virtual environment already exists: $VenvDir"
    }

    $dependenciesOk = $false
    if (-not $Force) {
        $previousEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $VenvPython -c "import litellm, fastapi, uvicorn, httpx, yaml, dotenv" 2>$null | Out-Null
        $dependenciesOk = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = $previousEap
    }

    if (-not $dependenciesOk) {
        Write-Host "Installing Python dependencies from requirements.txt ..."
        & $VenvPython -m pip install --disable-pip-version-check -r (Join-Path $Root "requirements.txt")
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: pip install failed." -ForegroundColor Red
            exit $LASTEXITCODE
        }
    }
    else {
        Write-Host "Python dependencies are already installed."
    }

    $envFile = Join-Path $Root ".env"
    if (-not (Test-Path -LiteralPath $envFile)) {
        Copy-Item -LiteralPath (Join-Path $Root ".env.example") -Destination $envFile
        Write-Host "Created .env from .env.example. Fill in real values before starting:"
        Write-Host "  notepad .env"
    }
    else {
        Write-Host ".env already exists; left unchanged."
    }

    Write-Host ""
    Write-Host "Setup complete."
    Write-Host "Next steps:"
    Write-Host "  1. Edit .env: set LITELLM_MASTER_KEY and (optional) a real GEMINI_API_KEY (never commit .env)."
    Write-Host "     No Gemini key? Install Ollama and run: ollama pull qwen2.5:0.5b"
    Write-Host "  2. .\start.ps1          (starts the OpenAI-compatible gateway on http://127.0.0.1:4000/v1)"
    Write-Host "  3. .\start-webui.ps1    (local chat UI on http://127.0.0.1:8080)"
    Write-Host "  4. .\test.ps1 -Integration   (unit tests + live gateway check; uses Gemini or local fallback)"
}
finally {
    Pop-Location
}
