"""Registration Radar API, under /api/regulatory/radar. Anyone with Regulatory & Actives access reads; admins and
regulatory specialists run checks."""
from fastapi import APIRouter, Depends, HTTPException

from app.db.connection import db
from app.middleware.auth import AuthUser, require_roles
from app.regulatory.radar import sources
from app.regulatory.radar.competitors import GROUPS
from app.regulatory.radar.pipeline import EVENT_LABELS, CheckRunning, filing_out, latest_run, start_check

router = APIRouter()
EDITORS = ("admin", "regulatory_specialist")


@router.get("")
async def list_filings():
    """Every filing dated within the window (newest first), the countries with the documents their last check read,
    and the latest run. The page filters by period, country, event and competitor itself."""
    since = sources.window_start()
    rows = await db.query_many(
        "SELECT * FROM reg_radar_filings WHERE event_date >= $1 ORDER BY event_date DESC, product", [since])
    data = [{k: v for k, v in filing_out(r).items() if k not in ("run_id", "found_run")} for r in rows]
    snapshots = {s["country"]: s for s in await db.query_many("SELECT country, documents, taken_at FROM reg_radar_snapshots")}
    countries = [{**c, "documents": (snapshots.get(c["code"]) or {}).get("documents") or [],
                  "checked_at": (snapshots.get(c["code"]) or {}).get("taken_at")} for c in sources.COUNTRIES]
    return {"countries": countries, "groups": list(GROUPS), "events": EVENT_LABELS, "since": since,
            "data": data, "total": len(data), "run": await latest_run()}


@router.get("/check")
async def check_status():
    return {"run": await latest_run()}


@router.post("/check", status_code=202)
async def run_check(user: AuthUser = Depends(require_roles(*EDITORS))):
    try:
        return await start_check(user.id)
    except CheckRunning as error:
        raise HTTPException(status_code=409, detail={"error": str(error), "run": error.run})
