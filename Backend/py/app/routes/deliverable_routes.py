"""Saved deliverables: the pages a user generated, kept so the team can reopen and export them again.

The pages are built in the browser from module data (Frontend/src/components/deliverables/content.ts);
this API only stores and lists them. Everyone with Deliverables access sees the team's list; only the
creator or an admin can delete one.
"""
import json
import re
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from app.db.connection import db
from app.middleware.auth import AuthUser, get_current_user
from app.services.activity import log_activity

router = APIRouter()

TEMPLATES = ("patent-landscape", "paper-digest", "teardown", "quarterly-deck")
MAX_PAGES = 60
MAX_BYTES = 300_000  # the largest template is ~20 KB of text
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _clean_pages(raw) -> list[dict]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_PAGES:
        raise HTTPException(status_code=400, detail=f"pages must be a list of 1 to {MAX_PAGES} pages")
    pages = []
    for p in raw:
        if not isinstance(p, dict):
            raise HTTPException(status_code=400, detail="Each page needs a title, points and sources")
        title, points, sources = p.get("title"), p.get("points"), p.get("sources")
        if not isinstance(title, str) or not isinstance(points, list) or not isinstance(sources, list):
            raise HTTPException(status_code=400, detail="Each page needs a title, points and sources")
        pages.append({
            "title": title[:200],
            "points": [str(x)[:2000] for x in points][:200],
            "sources": [str(x)[:300] for x in sources][:50],
        })
    return pages


def _check_id(deliverable_id: str) -> None:
    if not UUID_RE.match(deliverable_id):
        raise HTTPException(status_code=404, detail="Deliverable not found")


@router.get("")
@router.get("/")
async def list_deliverables(limit: int = 30):
    rows = await db.query_many(
        """SELECT d.id, d.template_type, d.title, d.created_at, d.created_by,
                  COALESCE(jsonb_array_length(d.content->'pages'), 0) AS page_count, u.name AS created_by_name
             FROM deliverables d LEFT JOIN users u ON u.id = d.created_by
            WHERE d.title IS NOT NULL
            ORDER BY d.created_at DESC LIMIT $1""",
        [max(1, min(100, limit))],
    )
    return {"deliverables": rows}


@router.get("/{deliverable_id}")
async def get_deliverable(deliverable_id: str):
    _check_id(deliverable_id)
    row = await db.query_one(
        """SELECT d.id, d.template_type, d.title, d.content, d.created_at, d.created_by, u.name AS created_by_name
             FROM deliverables d LEFT JOIN users u ON u.id = d.created_by
            WHERE d.id = $1 AND d.title IS NOT NULL""",
        [deliverable_id],
    )
    if not row:
        raise HTTPException(status_code=404, detail="Deliverable not found")
    content = row.pop("content") or {}
    row["pages"] = content.get("pages", []) if isinstance(content, dict) else []
    return row


@router.post("", status_code=201)
@router.post("/", status_code=201)
async def save_deliverable(request: Request, body: dict = Body(...), user: AuthUser = Depends(get_current_user)):
    template = body.get("template")
    if template not in TEMPLATES:
        raise HTTPException(status_code=400, detail=f"template must be one of {', '.join(TEMPLATES)}")
    title = str(body.get("title") or "").strip()[:255]
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    pages = _clean_pages(body.get("pages"))
    content = {"pages": pages}
    if len(json.dumps(content)) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="This deliverable is too large to save")

    deliverable_id = str(uuid.uuid4())
    await db.execute(
        """INSERT INTO deliverables (id, template_type, title, created_by, content, created_at, updated_at)
           VALUES ($1, $2, $3, $4, $5, NOW(), NOW())""",
        [deliverable_id, template, title, user.id, content],
    )
    await log_activity(
        user.id, "deliverable.save", resource_type="deliverable", resource_id=deliverable_id,
        details={"template": template, "pages": len(pages)}, request=request,
    )
    return {"id": deliverable_id, "title": title, "page_count": len(pages)}


@router.delete("/{deliverable_id}")
async def delete_deliverable(deliverable_id: str, request: Request, user: AuthUser = Depends(get_current_user)):
    _check_id(deliverable_id)
    row = await db.query_one("SELECT created_by FROM deliverables WHERE id = $1 AND title IS NOT NULL", [deliverable_id])
    if not row:
        raise HTTPException(status_code=404, detail="Deliverable not found")
    if row["created_by"] != user.id and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only the person who saved it or an admin can delete it")
    await db.execute("DELETE FROM deliverables WHERE id = $1", [deliverable_id])
    await log_activity(user.id, "deliverable.delete", resource_type="deliverable", resource_id=deliverable_id, request=request)
    return {"deleted": True}
