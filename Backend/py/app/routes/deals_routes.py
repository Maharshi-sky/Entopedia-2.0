"""Deals & Investments: deals found in Google News and read by the AI (app/deals).

Everyone with module access lists them; admins start a refresh and mark a deal as not relevant.
"""
import re
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from app.db.connection import db
from app.deals import alerts
from app.deals.extract import DEAL_TYPES, SEGMENTS, STATUSES, canonical_parties
from app.deals.refresh import known_parties
from app.deals.refresh import DealRefreshRunning, latest_run, start_refresh
from app.middleware.auth import AuthUser, get_current_user, require_roles
from app.services.activity import log_activity
from app.utils.logger import logger

router = APIRouter(dependencies=[Depends(get_current_user)])

COLUMNS = """id, deal_date, deal_type, company, counterparties, headline, amount, currency, stake_percent, stage,
  segment, region, sources, status, manual, edited_at"""


@router.get("")
@router.get("/")
async def list_deals(type: str | None = None, segment: str | None = None, limit: int = 300, offset: int = 0):
    where = ["NOT dismissed"]
    params: list = []
    if type:
        if type not in DEAL_TYPES:
            raise HTTPException(status_code=400, detail=f"type must be one of {', '.join(DEAL_TYPES)}")
        params.append(type)
        where.append(f"deal_type = ${len(params)}")
    if segment:
        if segment not in SEGMENTS:
            raise HTTPException(status_code=400, detail="Unknown segment")
        params.append(segment)
        where.append(f"segment = ${len(params)}")
    clause = " AND ".join(where)
    try:
        total = await db.query_one(f"SELECT count(*) AS n FROM deals WHERE {clause}", params)
        rows = await db.query_many(
            f"""SELECT {COLUMNS} FROM deals WHERE {clause}
                 ORDER BY deal_date DESC, created_at DESC LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}""",
            [*params, max(1, min(500, limit)), max(0, offset)],
        )
    except Exception as error:  # noqa: BLE001
        logger.error(f"Deals list error: {error}")
        raise HTTPException(status_code=500, detail="Failed to fetch deals")
    return {"data": rows, "total": int(total["n"])}


@router.get("/refresh", dependencies=[Depends(require_roles("admin"))])
async def refresh_status():
    run = await latest_run()
    stats = await db.query_one(
        """SELECT (SELECT count(*) FROM deals WHERE NOT dismissed) AS listed,
                  (SELECT count(*) FROM deals WHERE dismissed) AS dismissed,
                  (SELECT count(*) FROM deal_articles) AS headlines_read""",
        [],
    )
    return {"run": run, "stats": stats}


@router.post("/refresh", status_code=202)
async def trigger_refresh(years: int = 2, user: AuthUser = Depends(require_roles("admin"))):
    if not 1 <= years <= 5:
        raise HTTPException(status_code=400, detail="years must be between 1 and 5")
    try:
        return await start_refresh(user.id, years)
    except DealRefreshRunning as error:
        raise HTTPException(status_code=409, detail={"error": str(error), "run": error.run})


@router.post("/{deal_id}/dismiss")
async def dismiss_deal(deal_id: str, request: Request, user: AuthUser = Depends(require_roles("admin"))):
    try:
        row = await db.query_one("UPDATE deals SET dismissed = TRUE, updated_at = NOW() WHERE id = $1::uuid RETURNING id", [deal_id])
    except Exception:  # noqa: BLE001 — not a uuid
        row = None
    if not row:
        raise HTTPException(status_code=404, detail="Deal not found")
    await log_activity(user.id, "deal.dismiss", resource_type="deal", resource_id=deal_id, request=request)
    return {"dismissed": True}


# ---- admin edits and hand-added deals ---------------------------------------------------------------------

URL_RE = re.compile(r"^https?://[^\s]{3,1000}$")


def _text(body: dict, key: str, limit: int, required: bool = False):
    value = body.get(key)
    text = " ".join(str(value).split())[:limit] if value is not None else ""
    if required and not text:
        raise HTTPException(status_code=400, detail=f"{key} is required")
    return text or None


def clean_deal(body: dict, partial: bool) -> dict:
    """Validate an admin's deal fields. partial=True (edit): only the fields sent are checked and returned."""
    out: dict = {}

    def has(key: str) -> bool:
        return not partial or key in body

    if has("deal_type"):
        if body.get("deal_type") not in DEAL_TYPES:
            raise HTTPException(status_code=400, detail=f"deal_type must be one of {', '.join(DEAL_TYPES)}")
        out["deal_type"] = body["deal_type"]
    if has("segment"):
        if body.get("segment") not in SEGMENTS:
            raise HTTPException(status_code=400, detail="Unknown segment")
        out["segment"] = body["segment"]
    if has("status"):
        if body.get("status") not in STATUSES:
            raise HTTPException(status_code=400, detail=f"status must be one of {', '.join(STATUSES)}")
        out["status"] = body["status"]
    if has("deal_date"):
        try:
            out["deal_date"] = date.fromisoformat(str(body.get("deal_date"))[:10])
        except ValueError:
            raise HTTPException(status_code=400, detail="deal_date must be YYYY-MM-DD")
        if out["deal_date"] > date.today():
            raise HTTPException(status_code=400, detail="deal_date can't be in the future")
    for key, limit, required in (("company", 255, True), ("headline", 300, True), ("stage", 100, False), ("region", 100, False)):
        if has(key):
            out[key] = _text(body, key, limit, required)
    if has("counterparties"):
        raw = body.get("counterparties") or []
        if not isinstance(raw, list):
            raise HTTPException(status_code=400, detail="counterparties must be a list")
        out["counterparties"] = [n for n in (" ".join(str(x).split())[:150] for x in raw) if n][:6]
    if has("amount") or has("currency"):
        amount, currency = body.get("amount"), body.get("currency")
        if amount in (None, ""):
            out["amount"], out["currency"] = None, None
        else:
            try:
                value = Decimal(str(amount))
            except InvalidOperation:
                raise HTTPException(status_code=400, detail="amount must be a number")
            if value <= 0 or currency not in ("USD", "INR"):
                raise HTTPException(status_code=400, detail="amount must be positive, with currency USD (millions) or INR (crore)")
            out["amount"], out["currency"] = value, currency
    if has("stake_percent"):
        stake = body.get("stake_percent")
        if stake in (None, ""):
            out["stake_percent"] = None
        else:
            try:
                out["stake_percent"] = Decimal(str(stake))
            except InvalidOperation:
                raise HTTPException(status_code=400, detail="stake_percent must be a number")
            if not 0 < out["stake_percent"] <= 100:
                raise HTTPException(status_code=400, detail="stake_percent must be between 0 and 100")
    return out


@router.post("", status_code=201)
@router.post("/", status_code=201)
async def add_deal(request: Request, body: dict = Body(...), user: AuthUser = Depends(require_roles("admin"))):
    """An admin adds a deal the search missed. A source link is required, so every deal can be checked."""
    fields = clean_deal(body, partial=False)
    url, outlet = body.get("source_url"), _text(body, "source", 255)
    if not isinstance(url, str) or not URL_RE.match(url.strip()):
        raise HTTPException(status_code=400, detail="source_url must be a link to the article (http/https)")
    fields["counterparties"] = canonical_parties(fields.get("counterparties", []), await known_parties())
    source = {"source": outlet or "Added by admin", "url": url.strip(), "published": fields["deal_date"].isoformat()}
    deal_id = str(uuid.uuid4())
    await db.execute(
        """INSERT INTO deals (id, deal_key, deal_date, deal_type, company, counterparties, headline, amount, currency,
                              stake_percent, stage, segment, region, sources, status, manual, edited_by, edited_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, TRUE, $16, NOW())""",
        [deal_id, f"manual|{deal_id}", fields["deal_date"], fields["deal_type"], fields["company"], fields["counterparties"],
         fields["headline"], fields.get("amount"), fields.get("currency"), fields.get("stake_percent"), fields.get("stage"),
         fields["segment"], fields.get("region"), [source], fields["status"], user.id],
    )
    await log_activity(user.id, "deal.add", resource_type="deal", resource_id=deal_id, request=request)
    try:
        await alerts.alert_deal_id(deal_id)
    except Exception as error:  # noqa: BLE001
        logger.warning(f"Deals: competitor alert failed: {error}")
    return {"id": deal_id}


@router.patch("/{deal_id}")
async def edit_deal(deal_id: str, request: Request, body: dict = Body(...), user: AuthUser = Depends(require_roles("admin"))):
    """An admin corrects a deal. Later refreshes keep these values (they only add sources)."""
    fields = clean_deal(body, partial=True)
    if not fields:
        raise HTTPException(status_code=400, detail="Nothing to change")
    if "counterparties" in fields:
        fields["counterparties"] = canonical_parties(fields["counterparties"], await known_parties())
    sets = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(fields))
    try:
        row = await db.query_one(
            f"""UPDATE deals SET {sets}, edited_by = ${len(fields) + 2}, edited_at = NOW(), updated_at = NOW()
                 WHERE id = $1::uuid RETURNING id""",
            [deal_id, *fields.values(), user.id],
        )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 -- not a uuid
        row = None
    if not row:
        raise HTTPException(status_code=404, detail="Deal not found")
    await log_activity(user.id, "deal.edit", resource_type="deal", resource_id=deal_id,
                       details={"fields": sorted(fields)}, request=request)
    return {"id": deal_id, "changed": sorted(fields)}

