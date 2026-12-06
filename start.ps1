# One-command local start (Windows PowerShell). Builds the UI if needed and serves UI + API on :8000.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if ((Test-Path ".venv") -and (Test-Path ".venv\Scripts\python.exe")) {
    & .\.venv\Scripts\python -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)"
    if ($LASTEXITCODE -ne 0) {
        Remove-Item -LiteralPath ".venv" -Recurse -Force
    }
}
if (-not (Test-Path ".venv")) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3.12 -m venv .venv
    } elseif (Test-Path "$env:LocalAppData\Programs\Python\Python312\python.exe") {
        & "$env:LocalAppData\Programs\Python\Python312\python.exe" -m venv .venv
    } else {
        python -m venv .venv
    }
    .\.venv\Scripts\python -m pip install -r backend\requirements.txt
}
if (-not (Test-Path "frontend\dist")) {
    Push-Location frontend; npm install; npm run build; Pop-Location
}
Set-Location backend
Write-Host "Open http://127.0.0.1:8000  (API docs: http://127.0.0.1:8000/docs)"
..\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
