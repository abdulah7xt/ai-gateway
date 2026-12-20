function Import-DotEnvFile {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        return
    }

    foreach ($rawLine in (Get-Content -LiteralPath $Path -Encoding UTF8)) {
        $line = $rawLine.Trim()
        if ($line.Length -eq 0 -or $line.StartsWith("#")) {
            continue
        }

        $separator = $line.IndexOf("=")
        if ($separator -lt 1) {
            continue
        }

        $name = $line.Substring(0, $separator).Trim()
        $value = $line.Substring($separator + 1).Trim()

        if ($value.Length -ge 2) {
            $first = $value[0]
            $last = $value[$value.Length - 1]
            if (($first -eq '"' -and $last -eq '"') -or ($first -eq "'" -and $last -eq "'")) {
                $value = $value.Substring(1, $value.Length - 2)
            }
        }

        # Values already exported in the shell take precedence over .env.
        if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, "Process"))) {
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

function Set-Utf8PythonEnvironment {
    # LiteLLM prints a Unicode startup banner; without UTF-8 stdio Python
    # crashes with UnicodeEncodeError when output is redirected or the console
    # uses a legacy Windows code page.
    if ([string]::IsNullOrWhiteSpace($env:PYTHONIOENCODING)) {
        $env:PYTHONIOENCODING = "utf-8"
    }
    if ([string]::IsNullOrWhiteSpace($env:PYTHONUTF8)) {
        $env:PYTHONUTF8 = "1"
    }
}
