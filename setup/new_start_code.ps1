$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$python = Join-Path (Get-Location).Path '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    Write-Error 'Run setup/setup.ps1 first to create the Python environment.'
    exit 1
}
& $python -m dodo.start_code
exit $LASTEXITCODE
