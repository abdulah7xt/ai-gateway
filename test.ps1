[CmdletBinding()]
param(
    [switch]$Integration,

    [switch]$SkipChat,

    [ValidateRange(1, 65535)]
    [int]$Port = 4100
)

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path -LiteralPath $PSScriptRoot).Path
. (Join-Path $Root "scripts\common.ps1")

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host "ERROR: Project virtual environment is missing: $Python" -ForegroundColor Red
    Write-Host "Run .\setup.ps1 first."
    exit 1
}

# Run Python with stdout+stderr captured to a temp file and echoed to the host.
# Windows PowerShell 5.1 turns native stderr into error records when a caller
# redirects output, which would trip $ErrorActionPreference = "Stop".
function Invoke-ProjectPython {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)

    $outFile = [System.IO.Path]::GetTempFileName()
    $errFile = [System.IO.Path]::GetTempFileName()
    try {
        $argList = ($Arguments | ForEach-Object {
            if ($_ -match '\s') { '"' + $_ + '"' } else { $_ }
        }) -join ' '
        $proc = Start-Process -FilePath $Python -ArgumentList $argList -WorkingDirectory $Root -PassThru -Wait -NoNewWindow -RedirectStandardOutput $outFile -RedirectStandardError $errFile
        $exitCode = $proc.ExitCode
        if (Test-Path -LiteralPath $outFile) {
            Get-Content -LiteralPath $outFile -Encoding UTF8 -ErrorAction SilentlyContinue |
                ForEach-Object { Write-Host $_ }
        }
        if (Test-Path -LiteralPath $errFile) {
            Get-Content -LiteralPath $errFile -Encoding UTF8 -ErrorAction SilentlyContinue |
                ForEach-Object { Write-Host $_ }
        }
    }
    finally {
        Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    }
    return $exitCode
}

Set-Utf8PythonEnvironment
Push-Location -LiteralPath $Root
try {
    Write-Host "==> Unit tests"
    $code = Invoke-ProjectPython -Arguments @("-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v")
    if ($code -ne 0) {
        Write-Host "Unit tests failed." -ForegroundColor Red
        exit $code
    }

    Write-Host ""
    Write-Host "==> Secret scan"
    $code = Invoke-ProjectPython -Arguments @("scripts\check_secrets.py")
    if ($code -ne 0) {
        Write-Host "Secret scan failed." -ForegroundColor Red
        exit $code
    }

    Write-Host ""
    Write-Host "==> Fallback routing self-test (mock upstream, no API key or quota)"
    $code = Invoke-ProjectPython -Arguments @("scripts\test_fallback.py")
    if ($code -ne 0) {
        Write-Host "Fallback routing test failed." -ForegroundColor Red
        exit $code
    }

    if ($Integration) {
        Write-Host ""
        Write-Host "==> Live gateway integration test on port $Port"
        $logOut = Join-Path $env:TEMP ("ai-gateway-test-{0}-{1}.out.log" -f $PID, $Port)
        $logErr = Join-Path $env:TEMP ("ai-gateway-test-{0}-{1}.err.log" -f $PID, $Port)
        Remove-Item -LiteralPath $logOut, $logErr -Force -ErrorAction SilentlyContinue
        $startScript = Join-Path $Root "start.ps1"
        $proc = $null
        $smokeExit = 1
        try {
            $argLine = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Port {1}' -f $startScript, $Port
            $proc = Start-Process -FilePath "powershell.exe" -ArgumentList $argLine -PassThru -WindowStyle Hidden -RedirectStandardOutput $logOut -RedirectStandardError $logErr

            $ready = $false
            for ($i = 0; $i -lt 90; $i++) {
                Start-Sleep -Milliseconds 500
                if ($proc.HasExited) {
                    break
                }
                try {
                    $health = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/health/liveliness" -f $Port) -TimeoutSec 2
                    if ([string]$health -match "alive") {
                        $ready = $true
                        break
                    }
                }
                catch {
                    # Keep waiting while the proxy starts.
                }
            }

            if (-not $ready) {
                Write-Host "Gateway did not become ready on port $Port." -ForegroundColor Red
                if (Test-Path -LiteralPath $logOut) {
                    Write-Host "--- start output ---"
                    Get-Content -LiteralPath $logOut -ErrorAction SilentlyContinue | Select-Object -Last 25 | ForEach-Object { Write-Host $_ }
                }
                if (Test-Path -LiteralPath $logErr) {
                    Write-Host "--- start errors ---"
                    Get-Content -LiteralPath $logErr -ErrorAction SilentlyContinue | Select-Object -Last 25 | ForEach-Object { Write-Host $_ }
                }
                exit 1
            }

            $smokeArgs = @("scripts\smoke_test.py", "--base-url", ("http://127.0.0.1:{0}" -f $Port))
            if ($SkipChat) {
                $smokeArgs += "--skip-chat"
            }
            $smokeExit = Invoke-ProjectPython -Arguments $smokeArgs
        }
        finally {
            if ($proc -and -not $proc.HasExited) {
                & taskkill.exe /PID $proc.Id /T /F 2>$null | Out-Null
            }
            Start-Sleep -Milliseconds 700
            Remove-Item -LiteralPath $logOut, $logErr -Force -ErrorAction SilentlyContinue
        }

        if ($smokeExit -ne 0) {
            Write-Host "Live gateway integration test failed." -ForegroundColor Red
            exit $smokeExit
        }
    }

    Write-Host ""
    Write-Host "All requested tests passed." -ForegroundColor Green
    if (-not $Integration) {
        Write-Host "Tip: run '.\test.ps1 -Integration -SkipChat' to test a live gateway without chat,"
        Write-Host "     or '.\test.ps1 -Integration' to include a chat completion (Gemini, or local fallback)."
    }
    exit 0
}
finally {
    Pop-Location
}
