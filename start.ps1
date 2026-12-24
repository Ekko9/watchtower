param([ValidateRange(1,65535)][int]$Port=8080)
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
if (!(Test-Path .venv\Scripts\python.exe)) {
  py -3.13 -m venv .venv
  if ($LASTEXITCODE) {throw 'Python 3.13 is required'}
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$hash = (Get-FileHash requirements.txt).Hash
if (!(Test-Path .venv\watch-version) -or (Get-Content .venv\watch-version) -ne $hash) {
  & $python -m pip install --no-deps -r requirements.txt
  if ($LASTEXITCODE) {throw 'Install failed'}
  Set-Content .venv\watch-version $hash
}
Write-Host 'First admin setup: in another terminal with the same project directory and database settings, run'
Write-Host '  .\.venv\Scripts\python.exe -m watchtower.auth setup-code'
& $python -m uvicorn watchtower.main:app --host 127.0.0.1 --port $Port
