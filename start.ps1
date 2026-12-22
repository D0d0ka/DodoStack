$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# Create the virtual environment when it does not exist.
if (-not (Test-Path -LiteralPath '.venv' -PathType Container)) {
    if ($env:OS -eq 'Windows_NT' -and (Get-Command py -ErrorAction SilentlyContinue)) {
        & py -3 -m venv .venv
    } elseif (Get-Command python3 -ErrorAction SilentlyContinue) {
        & python3 -m venv .venv
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python -m venv .venv
    } else {
        throw 'Python 3 was not found. Install Python 3 and add it to PATH.'
    }
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}

# Use the environment directly, without requiring Activate.ps1 permissions.
if ($env:OS -eq 'Windows_NT') {
    $venvPython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
} else {
    $venvPython = Join-Path $PSScriptRoot '.venv/bin/python'
}
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    throw "Virtual environment Python was not found: $venvPython"
}

& $venvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

& $venvPython server.py
exit $LASTEXITCODE
