$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path '.venv/Scripts/python.exe')) {
    & py -3.13 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.13 is required.' }
}
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
& $python -m pip install --no-deps -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Could not install HttpRunner packages.' }
& $python -I -c "import yaml; from httprunner import HttpRunner, Config, RunRequest, Step"
if ($LASTEXITCODE -ne 0) { throw 'HttpRunner import failed.' }
Write-Host 'HttpRunner is ready. Start the application with .\start.ps1'
