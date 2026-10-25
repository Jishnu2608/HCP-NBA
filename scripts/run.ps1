# Start the app (API + built frontend) on http://localhost:8000
# Run from the repository root:  .\scripts\run.ps1
$root = Split-Path -Parent $PSScriptRoot
Push-Location "$root\backend"
# Forwarded headers are handled by the application (NBA_TRUSTED_PROXIES), never by uvicorn.
try { & .venv\Scripts\python -m uvicorn app.main:app --port 8000 --no-proxy-headers }
finally { Pop-Location }
