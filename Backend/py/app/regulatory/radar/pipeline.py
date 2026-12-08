"""
One Registration Radar check: each live register is read fresh (sources.py) and compared with what the previous
check saw.

  - A product the register dates within the window (new registration, renewal, cancellation) is stored as a filing
    in reg_radar_filings, with the register's date and what that date is (date_basis).
  - A product that wasn't there at the previous check and has no date of its own is stored as new, dated the day
    the check found it; a product that has gone is stored as removed. The first check of a country only records
    the products (reg_radar_snapshots), so nothing is reported as new just because it was never seen before.
  - A competitor's filing dated in the last NOTIFY_DAYS puts a notification in the bell of everyone with Regulatory &
    Actives access, once per filing and event.
  - Countries are checked side by side; one that can't be read keeps its previous results. One check at a time.
"""
import asyncio
from datetime import date, timedelta
from typing import Optional

from app.db.connection import db
from app.regulatory import runs
from app.regulatory.radar import sources
from app.utils.logger import logger
from app.utils.tasks import spawn

TABLE = "reg_radar_runs"
READ_TIMEOUT_S = 600
NOTIFY_DAYS = 45

EVENT_LABELS = {"new": "New registration", "renewal": "Renewal", "cancelled": "Cancelled", "transferred": "Transferred",
                "removed": "Removed from register"}
_DETAILS = ("country", "reg_no", "product", "company", "group", "category", "format", "household", "actives",
            "other_names", "url", "expires", "filed_year", "status")
# The filing's "group" (competitor) is stored as competitor_group: GROUP is an SQL keyword.
_COLUMN = {"group": "competitor_group"}


class CheckRunning(runs.CheckRunning):
    pass


async def latest_run() -> Optional[dict]:
    return await runs.latest(TABLE)


async def close_stale_runs() -> None:
    await runs.close_stale(TABLE)


def filing_out(row: dict) -> dict:
    """A stored filing as the API returns it (`group`, not competitor_group)."""
    result = dict(row)
    result["group"] = result.pop("competitor_group", None)
    return result


async def start_check(user_id: Optional[str]) -> dict:
    try:
        run = await runs.Run.start(
            TABLE, user_id, "A Registration Radar check is already running",
            countries={c: {"status": "waiting", "error": None, "registered": None, "events": None, "found": None}
                       for c in sources.LIVE},
        )
    except runs.CheckRunning as error:
        raise CheckRunning(str(error), error.run)
    spawn(_run(run))
    return dict(run.data)


def _brief(rec: dict) -> dict:
    """What the snapshot keeps of each product: enough to describe it if it disappears."""
    return {k: rec.get(k) for k in ("_id", "reg_no", "product", "company", "group", "category", "format", "household", "url")}


def _filed_year(value) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


async def _store(run_id: int, rec: dict, existing: Optional[dict], baseline: bool) -> Optional[dict]:
    """Saves a dated filing; returns it when it is new to us or its event changed (for notifications)."""
    changed = not existing or existing.get("event") != rec["event"] or existing.get("event_date") != rec["event_date"]
    doc = {**{k: rec.get(k) for k in _DETAILS}, "event": rec["event"], "event_label": EVENT_LABELS[rec["event"]],
           "event_date": rec["event_date"], "date_basis": rec["date_basis"], "reason": rec.get("reason")}
    doc["filed_year"] = _filed_year(doc.get("filed_year"))
    doc["expires"] = str(doc["expires"]) if doc.get("expires") not in (None, "") else None
    doc["actives"] = doc.get("actives") or []
    doc["other_names"] = [str(n) for n in doc.get("other_names") or []]
    previous = {"previous_event": existing.get("event"), "previous_event_date": existing.get("event_date")} \
        if existing and changed else {}
    fields = {**doc, **previous}
    columns = [_COLUMN.get(k, k) for k in fields]
    values = list(fields.values())
    n = len(values)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in columns)
    await db.execute(
        f"""INSERT INTO reg_radar_filings (id, {', '.join(columns)}, checked_at, run_id, found_at, found_run, baseline)
            VALUES ($1, {', '.join(f'${i}' for i in range(2, n + 2))}, NOW(), ${n + 2}, NOW(), ${n + 2}, ${n + 3})
            ON CONFLICT (id) DO UPDATE SET {updates}, checked_at = NOW(), run_id = EXCLUDED.run_id""",
        [rec["_id"], *values, run_id, baseline],
    )
    return {**doc, "_id": rec["_id"]} if changed else None


async def _country(run: runs.Run, code: str) -> list[dict]:
    path = f"countries.{code}"
    await run.set(**{f"{path}.status": "loading"})
    try:
        snapshot = await asyncio.wait_for(sources.READERS[code](), READ_TIMEOUT_S)
    except Exception as error:  # noqa: BLE001 -- this country keeps its previous results
        message = (str(error) or error.__class__.__name__)[:300]
        logger.warning(f"Radar: {code} register could not be read: {message}")
        await run.set(**{f"{path}.status": "failed", f"{path}.error": message})
        return []
    documents = [d.as_doc() for d in snapshot.documents]
    await run.set(**{f"{path}.status": "comparing", f"{path}.registered": len(snapshot.current),
                     f"{path}.documents": documents})

    previous = await db.query_one("SELECT items FROM reg_radar_snapshots WHERE country = $1", [code])
    before = {p["_id"]: p for p in (previous or {}).get("items") or []}
    baseline = previous is None
    existing = {r["id"]: r for r in await db.query_many(
        "SELECT id, event, event_date, status FROM reg_radar_filings WHERE country = $1", [code])}
    today = date.today().isoformat()
    changed: list[dict] = []
    found = 0

    async def keep(rec: dict) -> None:
        nonlocal found
        result = await _store(run.id, rec, existing.get(rec["_id"]), baseline)
        if result:
            changed.append(result)
            found += rec["_id"] not in existing

    for rec in snapshot.current.values():
        if rec["event"]:
            await keep(rec)
        elif not baseline and rec["_id"] not in before and rec["_id"] not in existing:
            await keep({**rec, "event": "new", "event_date": today,
                        "date_basis": "first seen by our check (the register gives no date)"})
    for rec in snapshot.events.values():
        await keep(rec)
    if not baseline:
        for gone_id, brief in before.items():
            if gone_id in snapshot.current or gone_id in snapshot.events:
                continue
            if (existing.get(gone_id) or {}).get("status") == "cancelled":
                continue
            await keep({**brief, "country": code, "actives": [], "other_names": [], "status": "cancelled",
                        "event": "removed", "event_date": today,
                        "date_basis": "no longer in the register (found by our check)"})

    await db.execute(
        """INSERT INTO reg_radar_snapshots (country, items, documents, taken_at, run_id) VALUES ($1, $2, $3, NOW(), $4)
           ON CONFLICT (country) DO UPDATE SET items = EXCLUDED.items, documents = EXCLUDED.documents,
             taken_at = NOW(), run_id = EXCLUDED.run_id""",
        [code, [_brief(r) for r in snapshot.current.values()], documents, run.id],
    )
    await run.set(**{f"{path}.status": "done", f"{path}.events": len(changed), f"{path}.found": found,
                     f"{path}.baseline": baseline})
    return changed


async def _recipients() -> list[str]:
    """Admins and everyone with Regulatory & Actives access."""
    rows = await db.query_many(
        """SELECT DISTINCT u.id FROM users u
             LEFT JOIN module_access ma ON ma.user_id = u.id AND ma.access_level <> 'none'
             LEFT JOIN modules m ON m.id = ma.module_id
            WHERE u.is_active AND u.deleted_at IS NULL AND (u.role = 'admin' OR m.slug = 'regulatory-actives')"""
    )
    return [str(r["id"]) for r in rows]


async def _notify(filings: list[dict]) -> int:
    cutoff = (date.today() - timedelta(days=NOTIFY_DAYS)).isoformat()
    due = [f for f in filings if f.get("group") and (f.get("event_date") or "") >= cutoff]
    if not due:
        return 0
    told = 0
    users = await _recipients()
    for f in due:
        name = sources.COUNTRIES[sources.ORDER.index(f["country"])]["name"]
        title = f"{f['group']}: {f['event_label'].lower()} in {name}"[:255]
        actives = ", ".join(f"{a['name']} {a.get('strength') or ''}".strip() for a in f.get("actives") or [])
        message = f"{f['product']}" + (f" ({actives})" if actives else "") + f", {f['company']}"
        data = {"filing_key": f"{f['_id']}:{f['event']}", "filing_id": f["_id"], "link": "/regulatory-actives?tab=radar"}
        for user_id in users:
            try:
                result = await db.execute(
                    """INSERT INTO notifications (user_id, type, title, message, severity, source_module, data, read, created_at)
                       VALUES ($1, 'competitor_registration', $2, $3, $4, 'regulatory-actives', $5, FALSE, NOW())
                       ON CONFLICT DO NOTHING""",
                    [user_id, title, message[:500], "high" if f["event"] == "new" else "medium", data],
                )
                told += result.endswith(" 1")
            except Exception as error:  # noqa: BLE001 -- a notification must never break the check
                logger.warning(f"Radar: notification for {user_id} failed: {error}")
    return told


async def _run(run: runs.Run) -> None:
    try:
        results = await asyncio.gather(*(_country(run, c) for c in sources.LIVE))
        changed = [f for country in results for f in country]
        told = await _notify(changed)
        failed = [c for c, v in (run.get("countries") or {}).items() if v.get("status") == "failed"]
        status = "failed" if len(failed) == len(sources.LIVE) else "partial" if failed else "done"
        await run.finish(status, notified=told, error=f"Could not read: {', '.join(failed)}" if failed else None)
        logger.info(f"Radar: check {run.id} {status}, {len(changed)} new or changed filing(s), {told} notification(s)")
    except Exception as error:  # noqa: BLE001
        logger.error(f"Radar: check {run.id} failed: {error}")
        await run.finish("failed", error=str(error)[:500])
