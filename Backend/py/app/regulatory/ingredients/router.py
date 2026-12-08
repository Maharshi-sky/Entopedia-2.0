"""Ingredients Watch API, under /api/regulatory/ingredients. Anyone with Regulatory & Actives access reads;
admins and regulatory specialists run checks and edit the ingredient list."""
from fastapi import APIRouter, Body, Depends, HTTPException

from app.db.connection import db
from app.middleware.auth import AuthUser, require_roles
from app.regulatory.ingredients import catalog, names, patents, sources
from app.regulatory.ingredients.pipeline import CheckRunning, latest_run, start_check
from app.regulatory.ingredients.sources.base import STATUSES

router = APIRouter()
EDITORS = ("admin", "regulatory_specialist")

SUMMARY_FIELDS = ("status", "label", "summary", "household", "previous_status", "changed_at", "checked_at")


def _strength_summary(strength: dict | None) -> dict | None:
    """The grid's strength cell: the maximum and the formats, without the per-format rows."""
    if not strength:
        return None
    return {k: strength.get(k) for k in ("kind", "max", "formats", "household_scope", "note")}


async def _country_sources() -> list[dict]:
    """Each country with the documents its latest check read and when."""
    rows = await db.query_many(
        """SELECT DISTINCT ON (country) country, documents, checked_at FROM reg_ingredient_findings
            WHERE status <> 'error' ORDER BY country, checked_at DESC"""
    )
    latest = {r["country"]: r for r in rows}
    return [{**c, "documents": (latest.get(c["code"]) or {}).get("documents") or [],
             "checked_at": (latest.get(c["code"]) or {}).get("checked_at")} for c in sources.countries()]


def _ingredient(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in ("key", "created_at", "updated_at")}


def _patent_doc(row: dict | None) -> dict | None:
    return {k: v for k, v in row.items() if k != "ingredient_id"} if row else None


@router.get("")
async def list_ingredients(include_untracked: bool = False):
    findings: dict[str, dict] = {}
    for f in await db.query_many(
        f"SELECT ingredient_id, country, strength, {', '.join(SUMMARY_FIELDS)} FROM reg_ingredient_findings"
    ):
        findings.setdefault(f["ingredient_id"], {})[f["country"]] = {
            **{k: f.get(k) for k in SUMMARY_FIELDS}, "strength": _strength_summary(f.get("strength"))}
    patent_docs = {p["ingredient_id"]: p for p in await db.query_many(
        "SELECT ingredient_id, regions, worldwide, verdict, checked_at, error FROM reg_ingredient_patents")}
    rows = await db.query_many(
        f"SELECT * FROM reg_ingredients {'' if include_untracked else 'WHERE tracked'} ORDER BY product_count DESC, name")
    data = [{**_ingredient(i), "findings": findings.get(i["id"], {}), "patents": patents.summary(patent_docs.get(i["id"]))}
            for i in rows]
    return {"countries": await _country_sources(), "statuses": STATUSES, "data": data, "total": len(data),
            "run": await latest_run()}


@router.get("/check")
async def check_status():
    return {"run": await latest_run()}


@router.post("/check", status_code=202)
async def run_check(body: dict = Body(default={}), user: AuthUser = Depends(require_roles(*EDITORS))):
    countries = body.get("countries") or None
    if countries is not None and (not isinstance(countries, list) or any(c not in sources.ORDER for c in countries)):
        raise HTTPException(status_code=400, detail=f"countries must be a list of {', '.join(sources.ORDER)}")
    try:
        return await start_check(user.id, countries, refresh_patents=bool(body.get("refresh_patents")))
    except CheckRunning as error:
        raise HTTPException(status_code=409, detail={"error": str(error), "run": error.run})


@router.post("", status_code=201)
async def add_ingredient(body: dict = Body(...), user: AuthUser = Depends(require_roles(*EDITORS))):
    name = str(body.get("name") or "").strip()
    if not 3 <= len(name) <= 120:
        raise HTTPException(status_code=400, detail="name must be 3 to 120 characters")
    aliases = body.get("aliases") or []
    if not isinstance(aliases, list) or len(aliases) > 20:
        raise HTTPException(status_code=400, detail="aliases must be a list of up to 20 names")
    try:
        return _ingredient(await catalog.add(name, [str(a)[:120] for a in aliases], user.id))
    except catalog.DuplicateIngredient as error:
        raise HTTPException(status_code=409, detail=str(error))


@router.get("/{ingredient_id}")
async def ingredient_detail(ingredient_id: str):
    ingredient = await db.query_one("SELECT * FROM reg_ingredients WHERE id::text = $1", [ingredient_id])
    if not ingredient:
        raise HTTPException(status_code=404, detail="Ingredient not found")
    order = {c: i for i, c in enumerate(sources.ORDER)}
    findings = sorted(
        [{k: v for k, v in f.items() if k != "ingredient_id"} for f in await db.query_many(
            "SELECT * FROM reg_ingredient_findings WHERE ingredient_id = $1", [ingredient["id"]])],
        key=lambda f: order.get(f["country"], 99))
    patent_row = await db.query_one("SELECT * FROM reg_ingredient_patents WHERE ingredient_id = $1", [ingredient["id"]])
    return {"ingredient": {**_ingredient(ingredient), "searched_names": await catalog.aliases_for(ingredient),
                           "known_names": names.KNOWN.get(ingredient["name"], {}).get("aliases", [])},
            "findings": findings, "countries": sources.countries(), "patents": _patent_doc(patent_row)}


@router.patch("/{ingredient_id}")
async def update_ingredient(ingredient_id: str, body: dict = Body(...), user: AuthUser = Depends(require_roles(*EDITORS))):
    changes: dict = {}
    if "aliases" in body:
        aliases = body["aliases"]
        if not isinstance(aliases, list) or len(aliases) > 20:
            raise HTTPException(status_code=400, detail="aliases must be a list of up to 20 names")
        changes["aliases"] = [str(a).strip()[:120] for a in aliases if str(a).strip()]
    if "tracked" in body:
        changes["tracked"] = bool(body["tracked"])
    if not changes:
        raise HTTPException(status_code=400, detail="Nothing to change (aliases, tracked)")
    sets = ", ".join(f"{k} = ${i}" for i, k in enumerate(changes, 3))
    row = await db.query_one(
        f"UPDATE reg_ingredients SET {sets}, edited_by = $2, updated_at = NOW() WHERE id::text = $1 RETURNING *",
        [ingredient_id, user.id, *changes.values()])
    if not row:
        raise HTTPException(status_code=404, detail="Ingredient not found")
    return _ingredient(row)
