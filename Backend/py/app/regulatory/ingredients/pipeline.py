"""
One check of the official registers: the ingredient list is brought up to date from the product library, every
country's files are downloaded fresh, and each ingredient's status in each country is saved with the register's
own words as evidence and the documents it came from.

  - Runs are logged in reg_ingredient_runs; only one at a time (unique index on the running run).
  - Countries are checked side by side. A country whose register can't be read keeps its previous results, and
    the run says which country failed and why.
  - When an ingredient's status in a country changes from the previous check, the finding records the old status
    and when it changed, and the run lists the changes.
  - Patents are searched alongside (patents.py), at most once a week per ingredient unless asked to refresh; a
    failed search keeps the previous result.
"""
import asyncio
from typing import Optional

from app.db.connection import db
from app.regulatory import runs
from app.regulatory.ingredients import catalog, patents, sources
from app.regulatory.ingredients.sources.base import STATUSES, Finding
from app.utils.logger import logger
from app.utils.tasks import spawn

TABLE = "reg_ingredient_runs"
LOAD_TIMEOUT_S = 300
CHECK_TIMEOUT_S = 240


class CheckRunning(runs.CheckRunning):
    pass


async def latest_run() -> Optional[dict]:
    return await runs.latest(TABLE)


async def close_stale_runs() -> None:
    await runs.close_stale(TABLE)


async def start_check(user_id: Optional[str], countries: Optional[list[str]] = None, refresh_patents: bool = False) -> dict:
    codes = [c for c in sources.ORDER if not countries or c in countries]
    if not codes:
        raise ValueError(f"countries must be among {', '.join(sources.ORDER)}")
    try:
        run = await runs.Run.start(
            TABLE, user_id, "A check of the registers is already running",
            countries={c: {"status": "waiting", "checked": 0, "total": None, "error": None, "documents": []} for c in codes},
            patents={"status": "waiting", "checked": 0, "total": None, "refresh": refresh_patents, "counts": None, "error": None},
            changes=[],
        )
    except runs.CheckRunning as error:
        raise CheckRunning(str(error), error.run)
    spawn(_run(run, codes, refresh_patents))
    return dict(run.data)


async def _patents(run: runs.Run, ingredients: list[dict], force: bool) -> None:
    await run.set(**{"patents.status": "searching", "patents.total": len(ingredients)})
    try:
        counts = await patents.refresh_all(ingredients, force, lambda done: run.set(**{"patents.checked": done}))
        status = "failed" if counts.get("failed") == len(ingredients) else "done"
        await run.set(**{"patents.status": status, "patents.counts": counts,
                         "patents.error": f"{counts['failed']} search(es) failed" if counts.get("failed") else None})
    except Exception as error:  # noqa: BLE001 -- statuses are saved regardless
        logger.warning(f"Ingredients: patent searches failed: {error}")
        await run.set(**{"patents.status": "failed", "patents.error": str(error)[:300]})


async def _save(run_id: int, code: str, ingredient: dict, finding: Finding, documents: list[dict]) -> Optional[dict]:
    """Stores a finding; returns the change {ingredient, country, from, to} when the status moved."""
    before = await db.query_one(
        "SELECT status, previous_status, changed_at FROM reg_ingredient_findings WHERE ingredient_id = $1 AND country = $2",
        [ingredient["id"], code],
    )
    doc = finding.as_doc()
    change = None
    previous_status, changed = (before or {}).get("previous_status"), (before or {}).get("changed_at")
    moved = before and finding.status != "error" and before.get("status") not in (None, "error", finding.status)
    if moved:
        change = {"ingredient": ingredient["name"], "country": code,
                  "from": STATUSES.get(before["status"], before["status"]), "to": STATUSES[finding.status]}
    elif not before:
        previous_status, changed = None, None
    await db.execute(
        """INSERT INTO reg_ingredient_findings (id, ingredient_id, country, status, label, summary, household, matched,
                                                details, evidence, formulations, strength, documents, checked_at, run_id,
                                                previous_status, changed_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, NOW(), $14, $15,
                   CASE WHEN $16 THEN NOW() ELSE $17::timestamptz END)
           ON CONFLICT (ingredient_id, country) DO UPDATE SET status = EXCLUDED.status, label = EXCLUDED.label,
             summary = EXCLUDED.summary, household = EXCLUDED.household, matched = EXCLUDED.matched,
             details = EXCLUDED.details, evidence = EXCLUDED.evidence, formulations = EXCLUDED.formulations,
             strength = EXCLUDED.strength, documents = EXCLUDED.documents, checked_at = NOW(), run_id = EXCLUDED.run_id,
             previous_status = EXCLUDED.previous_status, changed_at = EXCLUDED.changed_at""",
        [f"{ingredient['id']}:{code}", ingredient["id"], code, doc["status"], doc["label"], doc["summary"],
         doc["household"], doc["matched"], doc["details"], doc["evidence"], doc["formulations"], doc["strength"],
         documents, run_id, before["status"] if moved else previous_status, bool(moved), changed],
    )
    return change


async def _country(run: runs.Run, code: str, source, ingredients: list[dict], aliases: dict[str, list[str]]) -> list[dict]:
    path = f"countries.{code}"
    await run.set(**{f"{path}.status": "loading", f"{path}.total": len(ingredients)})
    try:
        documents = [d.as_doc() for d in await asyncio.wait_for(source.load(), LOAD_TIMEOUT_S)]
    except Exception as error:  # noqa: BLE001 -- this country keeps its previous results
        message = (str(error) or error.__class__.__name__)[:300]
        logger.warning(f"Ingredients: {code} register could not be read: {message}")
        await run.set(**{f"{path}.status": "failed", f"{path}.error": message})
        return []
    await run.set(**{f"{path}.status": "checking", f"{path}.documents": documents})

    changes, failed = [], 0
    for i, ingredient in enumerate(ingredients, 1):
        try:
            finding = await asyncio.wait_for(
                source.check(ingredient["name"], aliases[ingredient["id"]], ingredient.get("cas") or None), CHECK_TIMEOUT_S)
        except Exception as error:  # noqa: BLE001 -- one ingredient's failure doesn't stop the others
            failed += 1
            logger.warning(f"Ingredients: {code} check of {ingredient['name']} failed: {error}")
            finding = Finding("error", f"Could not be checked: {(str(error) or error.__class__.__name__)[:200]}")
        change = await _save(run.id, code, ingredient, finding, documents)
        if change:
            changes.append(change)
        await run.set(**{f"{path}.checked": i})
    await run.set(**{f"{path}.status": "done", f"{path}.failed": failed})
    return changes


async def _run(run: runs.Run, codes: list[str], refresh_patents: bool = False) -> None:
    try:
        synced = await catalog.sync_from_library()
        ingredients = await db.query_many("SELECT * FROM reg_ingredients WHERE tracked ORDER BY name")
        if not ingredients:
            raise RuntimeError("No ingredients to check: the product library names no active ingredients")
        aliases = {i["id"]: await catalog.aliases_for(i) for i in ingredients}
        await run.set(ingredients=len(ingredients), added=synced["added"])

        built = sources.build(codes)
        results, _ = await asyncio.gather(
            asyncio.gather(*(_country(run, c, built[c], ingredients, aliases) for c in codes)),
            _patents(run, ingredients, refresh_patents))
        changes = [c for country in results for c in country]

        failed = [c for c, v in (run.get("countries") or {}).items() if v.get("status") == "failed"]
        status = "failed" if len(failed) == len(codes) else "partial" if failed else "done"
        notes = [f"Could not read: {', '.join(failed)}"] if failed else []
        if run.get("patents.error"):
            notes.append(f"Patents: {run.get('patents.error')} (previous results kept)")
        await run.finish(status, changes=changes[:200], error="; ".join(notes) or None)
        logger.info(f"Ingredients: check {run.id} {status}, {len(ingredients)} ingredients, {len(changes)} change(s)")
    except Exception as error:  # noqa: BLE001
        logger.error(f"Ingredients: check {run.id} failed: {error}")
        await run.finish("failed", error=str(error)[:500])
