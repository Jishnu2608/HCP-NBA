# Start the app (API + built frontend) on http://localhost:8000
# Run from the repository root:  .\scripts\run.ps1
$root = Split-Path -Parent $PSScriptRoot
Push-Location "$root\backend"
# Forwarded headers are handled by the application (NBA_TRUSTED_PROXIES), never by uvicorn.
# The application writes its own access log (route templates, no ids or search text).
try { & .venv\Scripts\python -m uvicorn app.main:app --port 8000 --no-proxy-headers --no-access-log }
finally { Pop-Location }
