"""Research papers: found on OpenAlex, reviewed by the AI, listed in Competitor Intelligence.

Only reviewed papers with relevance >= MIN_RELEVANCE are listed. Admins start a refresh (search + review).
"""
from fastapi import APIRouter, Depends, HTTPException

from app.db.connection import db
from app.middleware.auth import AuthUser, get_current_user, require_roles
from app.papers.refresh import PaperRefreshRunning, latest_run, start_refresh
from app.papers.review import MIN_RELEVANCE
from app.utils.logger import logger

router = APIRouter(dependencies=[Depends(get_current_user)])

COLUMNS = """id, title, authors, journal, publisher, year, published_date, doi, url, abstract, open_access,
  cited_by, pests, actives, summary, insight, theme, relevance"""


@router.get("")
@router.get("/")
async def list_papers(
    q: str | None = None, theme: str | None = None, pest: str | None = None, active: str | None = None,
    publisher: str | None = None, open_access: bool | None = None, limit: int = 50, offset: int = 0,
):
    where = ["relevance >= $1"]
    params: list = [MIN_RELEVANCE]

    def add(sql: str, value) -> None:
        params.append(value)
        where.append(sql.replace("?", f"${len(params)}"))

    if q:
        add("(title ILIKE ? OR abstract ILIKE ? OR summary ILIKE ?)", f"%{q}%")
    if theme:
        add("theme = ?", theme)
    if pest:
        add("EXISTS (SELECT 1 FROM unnest(pests) x WHERE x ILIKE ?)", f"%{pest}%")
    if active:
        add("EXISTS (SELECT 1 FROM unnest(actives) x WHERE x ILIKE ?)", f"%{active}%")
    if publisher:
        add("publisher = ?", publisher)
    if open_access is not None:
        add("open_access = ?", open_access)

    clause = " AND ".join(where)
    try:
        total = await db.query_one(f"SELECT count(*) AS n FROM research_papers WHERE {clause}", params)
        rows = await db.query_many(
            f"""SELECT {COLUMNS} FROM research_papers WHERE {clause}
                 ORDER BY published_date DESC NULLS LAST, relevance DESC
                 LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}""",
            [*params, max(1, min(200, limit)), max(0, offset)],
        )
    except Exception as error:  # noqa: BLE001
        logger.error(f"Research papers error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch research papers")
    return {"data": rows, "total": int(total["n"])}


@router.get("/refresh", dependencies=[Depends(require_roles("admin"))])
async def refresh_status():
    run = await latest_run()
    stats = await db.query_one(
        """SELECT count(*) FILTER (WHERE relevance >= $1) AS listed,
                  count(*) FILTER (WHERE relevance IS NULL AND openalex_id IS NOT NULL) AS pending,
                  count(*) FILTER (WHERE relevance < $1) AS hidden
             FROM research_papers""",
        [MIN_RELEVANCE],
    )
    return {"run": run, "stats": stats}


@router.post("/refresh", status_code=202)
async def trigger_refresh(years: int = 3, user: AuthUser = Depends(require_roles("admin"))):
    if not 1 <= years <= 10:
        raise HTTPException(status_code=400, detail="years must be between 1 and 10")
    try:
        return await start_refresh(user.id, years)
    except PaperRefreshRunning as error:
        raise HTTPException(status_code=409, detail={"error": str(error), "run": error.run})
