# Starts the API with this project's own Python (.venv), whichever terminal or folder it is run from.
# Plain `python main.py` or `python -m uvicorn ...` uses whatever Python is first on PATH: without the venv activated
# that is the system Python, which lacks asyncpg, fastembed, pypdfium2 and the rest, and the app stops on import.
#
#   .\run.ps1               (from Backend\py)  restarts on code changes
#   .\run.ps1 --no-reload   no restarts
#   Backend\py\run.ps1      (from the repo root)
#
# Port, host and log level come from Backend\.env (see main.py).

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "No .venv in $PSScriptRoot. Create it once:" -ForegroundColor Red
    Write-Host "  python -m venv .venv"
    Write-Host "  .venv\Scripts\python.exe -m pip install -r requirements.txt"
    exit 1
}
& $python (Join-Path $PSScriptRoot "main.py") @args
