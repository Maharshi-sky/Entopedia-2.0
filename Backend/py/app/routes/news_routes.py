import re

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from app.db.connection import db
from app.middleware.auth import AuthUser, get_current_user, require_roles
from app.news.store import dismiss_story
from app.services.activity import log_activity
from app.news.http_client import HttpError
from app.news.image_proxy import cached_image
from app.news.refresh import RefreshOptions, RefreshRunningError, start_refresh, validate_options
from app.news.refresh import latest_run as news_latest_run
from app.news.scheduler import refresh_defaults
from app.utils.logger import logger
from app.utils.range import clamp_int

router = APIRouter(dependencies=[Depends(get_current_user)])

LIST_COLUMNS = """id, title, source, category, published_date, ai_summary, url, created_at,
  origin, brand, kind, topic, source_category, article_url, image_url, country"""

# The News page's date tabs ("today" = the last 24 hours). Anything else, or "all", = no date limit.
PERIODS = {"today": "24 hours", "1w": "7 days", "1m": "1 month", "3m": "3 months", "6m": "6 months"}

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


@router.get("")
@router.get("/")
async def list_news(
    limit: int | str | None = None, offset: int | str | None = None,
    category: str | None = None, brand: str | None = None, kind: str | None = None,
    origin: str | None = None, saved_only: str | None = None, source: str | None = None,
    period: str | None = None,
    user: AuthUser = Depends(get_current_user),
):
    """
    Stories, newest first, one per event: the same headline saved for several brands, and the same event
    reported by several outlets (cluster_key), are one story, with the other outlets in `more_sources`.

    kind: brand | related | company. Without it, brand and related stories (company news only on request).
    source: india = Indian outlets only.
    period: today (last 24 hours) | 1w | 1m | 3m | 6m | all (default) — by published date.
    """
    try:
        limit_v = clamp_int(limit, 50, 1, 500)
        offset_v = clamp_int(offset, 0, 0, 1_000_000)
        where: list[str] = []
        params: list = []

        def add(sql: str, value) -> None:
            params.append(value)
            where.append(sql.replace("?", f"${len(params)}"))

        if category:
            add("category = ?", category)
        if brand:
            add("brand = ?", brand)
        if kind in ("brand", "related", "company"):
            add("kind = ?", kind)
        else:
            where.append("(kind IS NULL OR kind IN ('brand', 'related'))")
        if source == "india":
            where.append("(origin <> 'google_news' OR source_in)")
        if origin in ("google_news", "manual"):
            add("origin = ?", origin)
        if period in PERIODS:
            add("published_date > NOW() - ?::text::interval", PERIODS[period])
        if saved_only == "true":
            add("id IN (SELECT news_id FROM saved_news WHERE user_id = ?)", user.id)

        filter_sql = f" WHERE {' AND '.join(where)}" if where else ""
        group = "COALESCE(CASE WHEN origin = 'google_news' THEN COALESCE(cluster_key, headline_key) END, id::text)"

        # The brands and outlets are gathered only for the page's stories (p), in one pass over the filtered rows
        # (agg). A subquery per story scanned every filtered row again for each one: seconds per page over ~30k.
        news = await db.query_many(
            f"""WITH f AS MATERIALIZED (SELECT {LIST_COLUMNS}, {group} AS grp FROM news{filter_sql}),
                  g AS (
                    SELECT DISTINCT ON (grp) f.* FROM f
                     ORDER BY grp, (kind = 'brand') DESC NULLS LAST, (image_url IS NOT NULL) DESC, published_date DESC NULLS LAST
                  ),
                  p AS (
                    SELECT * FROM g ORDER BY published_date DESC NULLS LAST, created_at DESC
                     LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
                  ),
                  agg AS (
                    SELECT grp,
                           json_agg(DISTINCT jsonb_build_object('brand', brand, 'kind', kind)) FILTER (WHERE brand IS NOT NULL) AS brands,
                           json_agg(DISTINCT jsonb_build_object('source', source, 'url', COALESCE(article_url, url))) AS outlets
                      FROM f WHERE grp IN (SELECT grp FROM p) GROUP BY grp
                  )
             SELECT {', '.join('p.' + c.strip() for c in LIST_COLUMNS.split(','))}, agg.brands, agg.outlets
               FROM p LEFT JOIN agg USING (grp)
              ORDER BY p.published_date DESC NULLS LAST, p.created_at DESC""",
            [*params, limit_v, offset_v],
        )
        for n in news:
            # the brand the story is about first, then related ones
            n["brands"] = sorted(n.get("brands") or [], key=lambda b: (b.get("kind") != "brand", b.get("brand") or ""))
            # the same event from the other outlets
            others = [o for o in (n.pop("outlets", None) or []) if o.get("source") != n.get("source")]
            n["more_sources"] = others or None
        total = await db.query_one(f"SELECT COUNT(DISTINCT {group})::int AS count FROM news{filter_sql}", params)

        return {"data": news, "pagination": {"limit": limit_v, "offset": offset_v, "total": total["count"] if total else 0}}
    except Exception as error:  # noqa: BLE001
        logger.error(f"News list error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch news")


@router.get("/brands")
async def list_brands():
    try:
        brands = await db.query_many(
            """SELECT b.name, b.about, b.search_terms, b.company, b.is_active,
                      (SELECT COUNT(*)::int FROM news n WHERE n.brand = b.name) AS stories,
                      (SELECT MAX(n.published_date) FROM news n WHERE n.brand = b.name) AS latest
                 FROM news_brands b ORDER BY b.id"""
        )
        return {"data": brands}
    except Exception as error:  # noqa: BLE001
        logger.error(f"News brands error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch news brands")


def _terms(value) -> list[str]:
    return [str(t).strip()[:80] for t in (value if isinstance(value, list) else []) if str(t).strip()][:10]


@router.post("/brands", status_code=201, dependencies=[Depends(require_roles("admin"))])
async def add_brand(request: Request, body: dict = Body(...), user: AuthUser = Depends(get_current_user)):
    """Admins add a brand to track (it is searched from the next refresh on)."""
    name = " ".join(str(body.get("name") or "").split())[:120]
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    if await db.query_one("SELECT id FROM news_brands WHERE lower(name) = lower($1)", [name]):
        raise HTTPException(status_code=409, detail="This brand is already tracked")
    company = str(body.get("company") or "").strip()[:120] or None
    brand = await db.query_one(
        """INSERT INTO news_brands (name, about, search_terms, exclude_terms, company, requires_context, is_active,
                                    created_at, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, TRUE, NOW(), NOW())
           RETURNING id, name, about, search_terms, exclude_terms, company, requires_context, is_active""",
        [name, str(body.get("about") or "")[:500], _terms(body.get("search_terms")), _terms(body.get("exclude_terms")),
         company, bool(body.get("requires_context"))],
    )
    await log_activity(user.id, "news.add_brand", resource_type="news_brand", resource_id=str(brand["id"]),
                       details={"name": name}, request=request)
    return brand


@router.patch("/brands/{brand_id}", dependencies=[Depends(require_roles("admin"))])
async def update_brand(brand_id: int, body: dict = Body(...)):
    changes: dict = {}
    if "is_active" in body:
        changes["is_active"] = bool(body["is_active"])
    for key in ("about", "company"):
        if key in body:
            changes[key] = str(body[key] or "").strip()[:500] or None
    for key in ("search_terms", "exclude_terms"):
        if key in body and isinstance(body[key], list):
            changes[key] = _terms(body[key])
    if "requires_context" in body:
        changes["requires_context"] = bool(body["requires_context"])
    if not changes:
        raise HTTPException(status_code=400, detail="Nothing to change")
    sets = ", ".join(f"{k} = ${i}" for i, k in enumerate(changes, 2))
    row = await db.query_one(f"UPDATE news_brands SET {sets}, updated_at = NOW() WHERE id = $1 RETURNING id",
                             [brand_id, *changes.values()])
    if not row:
        raise HTTPException(status_code=404, detail="Brand not found")
    return {"id": brand_id, "changed": sorted(changes)}


@router.get("/refresh", dependencies=[Depends(require_roles("admin"))])
async def refresh_status():
    try:
        run = await news_latest_run()
        return run or {"status": "idle"}
    except Exception as error:  # noqa: BLE001
        logger.error(f"News refresh status error: {error}")
        raise HTTPException(status_code=500, detail="Failed to read refresh status")


@router.post("/refresh", status_code=202, dependencies=[Depends(require_roles("admin"))])
async def trigger_refresh(
    days: int | None = None, country: str | None = None, ai: str | None = None, images: str | None = None,
    brand: list[str] | str | None = None, user: AuthUser = Depends(get_current_user),
):
    defaults = refresh_defaults()
    days_v = defaults["days"] if days is None else days
    country_v = country.upper() if country else defaults["country"]
    invalid = validate_options(days_v, country_v)
    if invalid:
        raise HTTPException(status_code=400, detail=invalid)

    brands = None
    if isinstance(brand, str) and brand:
        brands = [brand]
    elif isinstance(brand, list) and brand:
        brands = [str(b) for b in brand]

    try:
        run, task = await start_refresh(RefreshOptions(
            days=days_v, country=country_v, ai=ai != "false", images=images != "false",
            brands=brands, started_by="admin", user_id=user.id,
        ))
        return run
    except RefreshRunningError as error:
        raise HTTPException(status_code=409, detail={"error": str(error), "run": error.run})
    except Exception as error:  # noqa: BLE001
        logger.error(f"News refresh start error: {error}")
        raise HTTPException(status_code=400, detail=str(error))


@router.get("/categories/list")
async def categories_list():
    try:
        categories = await db.query_many("SELECT DISTINCT category FROM news WHERE category IS NOT NULL ORDER BY category")
        return {"categories": [c["category"] for c in categories]}
    except Exception as error:  # noqa: BLE001
        logger.error(f"Categories fetch error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch categories")


@router.get("/{news_id}/image")
async def news_image(news_id: str):
    if not UUID_RE.match(news_id):
        raise HTTPException(status_code=404, detail="News not found")
    try:
        story = await db.query_one("SELECT image_url, article_url FROM news WHERE id = $1", [news_id])
        if not story or not story.get("image_url"):
            raise HTTPException(status_code=404, detail="This story has no picture")

        image = await cached_image(story["image_url"], story.get("article_url"))
        return Response(
            content=image.bytes_,
            media_type=image.type,
            headers={
                "Cache-Control": "private, max-age=86400",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001
        message = str(error)
        logger.warning(f"News image {news_id}: {message}")
        # A picture that is gone for good (not found, refused, not an image) is dropped, so pages stop asking
        # for it and show the publisher tile. Timeouts and server errors may pass, so those are kept.
        permanent = (
            isinstance(error, HttpError) and error.status in (401, 403, 404, 410)
        ) or bool(re.search(r"not a picture|larger than|public address|only http", message))
        if permanent:
            try:
                await db.execute(
                    "UPDATE news SET image_url = NULL, image_error = $2, updated_at = NOW() WHERE id = $1",
                    [news_id, f"picture unavailable: {message}"[:200]],
                )
            except Exception:  # noqa: BLE001
                pass
        raise HTTPException(status_code=502, detail="The publisher did not return the picture")


@router.get("/{news_id}")
async def news_detail(news_id: str):
    if not UUID_RE.match(news_id):
        raise HTTPException(status_code=404, detail="News not found")
    try:
        news = await db.query_one(f"SELECT {LIST_COLUMNS}, content FROM news WHERE id = $1", [news_id])
        if not news:
            raise HTTPException(status_code=404, detail="News not found")
        return news
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001
        logger.error(f"News detail error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch news")


@router.post("/{news_id}/dismiss", dependencies=[Depends(require_roles("admin"))])
async def dismiss_news(news_id: str, request: Request, user: AuthUser = Depends(get_current_user)):
    """An admin marks a story not relevant: it is removed and later refreshes leave it out."""
    if not UUID_RE.match(news_id):
        raise HTTPException(status_code=404, detail="News not found")
    result = await dismiss_story(news_id)
    if not result:
        raise HTTPException(status_code=404, detail="News not found")
    await log_activity(user.id, "news.dismiss", resource_type="news", resource_id=news_id,
                       details={"title": result["title"][:200]}, request=request)
    return {"dismissed": news_id, "rows": result["rows"]}


@router.post("/{news_id}/save")
async def save_news(news_id: str, user: AuthUser = Depends(get_current_user)):
    try:
        await db.execute(
            "INSERT INTO saved_news (user_id, news_id, saved_at) VALUES ($1, $2, NOW()) ON CONFLICT DO NOTHING",
            [user.id, news_id],
        )
        return {"message": "News saved"}
    except Exception as error:  # noqa: BLE001
        logger.error(f"Save news error: {error}")
        raise HTTPException(status_code=500, detail="Failed to save news")


@router.delete("/{news_id}/save")
async def unsave_news(news_id: str, user: AuthUser = Depends(get_current_user)):
    if not UUID_RE.match(news_id):
        raise HTTPException(status_code=404, detail="News not found")
    await db.execute("DELETE FROM saved_news WHERE user_id = $1 AND news_id = $2", [user.id, news_id])
    return {"message": "News removed from saved"}


@router.post("/{news_id}/add-to-newsletter")
async def add_to_newsletter(news_id: str, body: dict | None = None):
    try:
        newsletter_id = (body or {}).get("newsletter_id")
        await db.execute(
            """INSERT INTO newsletter_items (newsletter_id, news_id, position)
               VALUES ($1, $2, (SELECT COALESCE(MAX(position), 0) + 1 FROM newsletter_items WHERE newsletter_id = $1))""",
            [newsletter_id, news_id],
        )
        return {"message": "Added to newsletter"}
    except Exception as error:  # noqa: BLE001
        logger.error(f"Add to newsletter error: {error}")
        raise HTTPException(status_code=500, detail="Failed to add to newsletter")
