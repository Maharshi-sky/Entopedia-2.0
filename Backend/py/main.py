"""
Starts the Entopedia 2.0 API (app/main.py) with uvicorn. Works the same on Windows, macOS and Linux.

    python main.py                 restarts on code changes (local development)
    python main.py --no-reload     no restarts (servers, or a long test run)

Use this project's own Python: `.venv\\Scripts\\python.exe main.py` or `.\\run.ps1` on Windows, or activate the venv
first. Plain `python` without the venv is the system Python, which stops with "No module named 'asyncpg'".

Settings come from Backend/.env:
  PORT       default 4000 (the frontend's ENTOPEDIA_API_URL points here)
  HOST       default 127.0.0.1 (this machine only); 0.0.0.0 when NODE_ENV=production, so a host can reach it
  LOG_LEVEL  default info
With NODE_ENV=production there are no restarts on code changes, whatever the flags.
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def main() -> None:
    here = Path(__file__).resolve().parent
    os.chdir(here)  # "app.main" is found, and code changes watched, from this folder wherever it is run from
    load_dotenv()

    production = os.getenv("NODE_ENV") == "production"
    host = os.getenv("HOST") or ("0.0.0.0" if production else "127.0.0.1")
    try:
        port = int(os.getenv("PORT") or 4000)
    except ValueError:
        sys.exit(f"PORT in .env is not a number: {os.getenv('PORT')!r}")
    reload = not production and "--no-reload" not in sys.argv[1:]

    # The system Python may have uvicorn but not the app's packages: say so here, before uvicorn starts and the
    # app fails deep inside an import.
    try:
        import asyncpg  # noqa: F401
        import uvicorn
    except ImportError as error:
        sys.exit(
            f"{error.name} is not installed for this Python ({sys.executable}).\n"
            "Run the project's venv instead: .venv\\Scripts\\python.exe main.py  (or .\\run.ps1)"
        )

    print(f"Starting the API on http://{host}:{port} · {'restarts on code changes' if reload else 'no reload'}")
    uvicorn.run(
        "app.main:app", host=host, port=port, reload=reload,
        reload_dirs=[str(here / "app")] if reload else None,
        log_level=(os.getenv("LOG_LEVEL") or "info").lower(),
    )


if __name__ == "__main__":
    main()
