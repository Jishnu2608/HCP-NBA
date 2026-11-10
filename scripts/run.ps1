# Start the app (API + built frontend) on http://localhost:8000
# Run from the repository root:  .\scripts\run.ps1
#   -Reload   restart the server whenever backend code changes (development only).
#             Frontend changes still need `npm run build`, or use `npm run dev` on :5173.
param([switch]$Reload)
$root = Split-Path -Parent $PSScriptRoot
Push-Location "$root\backend"
# Forwarded headers are handled by the application (NBA_TRUSTED_PROXIES), never by uvicorn.
# The application writes its own access log (route templates, no ids or search text).
$uvicornArgs = @("-m", "uvicorn", "app.main:app", "--port", "8000", "--no-proxy-headers", "--no-access-log")
if ($Reload) {
    # Watch the application code only, never the database files or the virtual environment.
    $uvicornArgs += @("--reload", "--reload-dir", "app")
}
try { & .venv\Scripts\python @uvicornArgs }
finally { Pop-Location }
