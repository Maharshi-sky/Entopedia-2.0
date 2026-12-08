"""
Brings the data only the MongoDB version of Entopedia has into Postgres, from a mongodump folder.

  python -m app.migrations.import_mongo_dump <dump folder>            counts only: what would be added (read-only)
  python -m app.migrations.import_mongo_dump <dump folder> --apply    adds it, in one transaction

Needs migration 24 (python -m app.migrations.run) and the bson module (pip install pymongo; only this tool uses it).

The MongoDB database started as a copy of this one (same UUIDs), so rows are added only when they are not here
yet (ON CONFLICT DO NOTHING on every unique key); nothing that is here is changed. Imported:

  competitor_products                      products added in the MongoDB version
  deals, deal_articles                     deals and the articles read for them
  news                                     stories whose link is not here yet
  reg_ingredients, reg_ingredient_*        Ingredients Watch (ingredients, findings, patents, check history)
  reg_radar_filings, _snapshots, _runs     Registration Radar

Left out: users, modules and access (this database is the source), logs and notifications (that copy's own use),
news verdicts (made by another AI model; ours re-sort), papers, patents, knowledge and Pest Vision (already here).
"""
import asyncio
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Optional

from dotenv import load_dotenv

load_dotenv()

from app.db.connection import db  # noqa: E402


def _bson():
    try:
        import bson  # noqa: PLC0415
    except ImportError:
        sys.exit("This tool reads the dump with the bson module: pip install pymongo")
    return bson


# (collection, table, key column the Mongo _id goes to, renamed fields)
PLAN: list[tuple[str, str, str, dict[str, str]]] = [
    ("competitor_products", "competitor_products", "id", {}),
    ("deals", "deals", "id", {}),
    ("deal_articles", "deal_articles", "url", {}),
    ("news", "news", "id", {}),
    ("reg_ingredients", "reg_ingredients", "id", {}),
    ("reg_ingredient_findings", "reg_ingredient_findings", "id", {}),
    ("reg_ingredient_patents", "reg_ingredient_patents", "ingredient_id", {}),
    ("reg_ingredient_runs", "reg_ingredient_runs", "id", {}),
    ("reg_radar_filings", "reg_radar_filings", "id", {"group": "competitor_group"}),
    ("reg_radar_snapshots", "reg_radar_snapshots", "country", {}),
    ("reg_radar_runs", "reg_radar_runs", "id", {}),
]
SERIAL_TABLES = ("reg_ingredient_runs", "reg_radar_runs")


def load(folder: str, collection: str) -> list[dict]:
    path = os.path.join(folder, f"{collection}.bson")
    if not os.path.isfile(path):
        return []
    with open(path, "rb") as f:
        return _bson().decode_all(f.read())


def _plain(value: Any) -> Any:
    """Mongo values as plain Python (ObjectId -> str), inside lists and dicts too."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool, datetime, date, Decimal)):
        return value
    return str(value)


def convert(value: Any, udt: str) -> Any:
    """A Mongo value as the Postgres column type expects it."""
    value = _plain(value)
    if value is None:
        return None
    if udt == "date":
        if isinstance(value, datetime):
            return value.date()
        return date.fromisoformat(str(value)[:10]) if str(value)[:10] else None
    if udt == "numeric":
        return Decimal(str(value))
    if udt in ("int2", "int4", "int8"):
        return int(value)
    if udt == "bool":
        return bool(value)
    if udt.startswith("_"):  # an array column
        items = value if isinstance(value, list) else [value]
        return [str(v) for v in items if v is not None]
    if udt in ("varchar", "text", "uuid"):
        return value if isinstance(value, str) else str(value)
    return value  # json/jsonb, timestamps


async def columns(table: str) -> dict[str, str]:
    rows = await db.query_many(
        """SELECT column_name, udt_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
              AND is_generated = 'NEVER' AND COALESCE(identity_generation, '') <> 'ALWAYS'""",  # the database fills those
        [table])
    return {r["column_name"]: r["udt_name"] for r in rows}


def rows_for(docs: list[dict], key: str, renames: dict[str, str], cols: dict[str, str]) -> list[dict]:
    rows = []
    for doc in docs:
        row: dict[str, Any] = {}
        for field, value in doc.items():
            name = key if field == "_id" else renames.get(field, field)
            if name in cols:
                row[name] = convert(value, cols[name])
        rows.append(row)
    return rows


async def _existing(table: str, column: str, values: list) -> set:
    if not values:
        return set()
    found = await db.query_many(f"SELECT {column}::text AS v FROM {table} WHERE {column}::text = ANY($1::text[])",
                                [[str(v) for v in values]])
    return {r["v"] for r in found}


async def plan_rows(folder: str) -> list[tuple[str, list[dict]]]:
    """Each table with the rows that are not here yet."""
    out: list[tuple[str, list[dict]]] = []
    for collection, table, key, renames in PLAN:
        cols = await columns(table)
        docs = load(folder, collection)
        if not cols:  # a table migration 24 adds: everything is new
            out.append((table, [{key: d.get("_id"), "_missing_table": True} for d in docs]))
            continue
        rows = rows_for(docs, key, renames, cols)
        for row in rows:
            if table in SERIAL_TABLES and row.get("status") == "running":
                row["status"] = "failed"  # not running here
                row["error"] = row.get("error") or "Imported unfinished"
        here = await _existing(table, key, [r.get(key) for r in rows])
        if table == "news":  # the same story saved under another id here
            urls = await _existing("news", "url", [r.get("url") for r in rows if r.get("url")])
            here |= {str(r[key]) for r in rows if r.get("url") in urls}
        if table == "competitor_products":
            links = await _existing("competitor_products", "product_link", [r.get("product_link") for r in rows if r.get("product_link")])
            here |= {str(r[key]) for r in rows if r.get("product_link") in links}
        if table == "deals":
            keys = await _existing("deals", "deal_key", [r.get("deal_key") for r in rows if r.get("deal_key")])
            here |= {str(r[key]) for r in rows if r.get("deal_key") in keys}
        out.append((table, [r for r in rows if str(r.get(key)) not in here]))
    return out


async def apply(planned: list[tuple[str, list[dict]]]) -> dict[str, int]:
    added: dict[str, int] = {}
    pool = db.get_pool()
    async with pool.acquire() as conn, conn.transaction():
        deal_ids: Optional[set] = None
        for table, rows in planned:
            count = 0
            for row in rows:
                if table == "deal_articles":
                    if deal_ids is None:
                        deal_ids = {r["id"] for r in await conn.fetch("SELECT id::text AS id FROM deals")}
                    if row.get("deal_id") and str(row["deal_id"]) not in deal_ids:
                        row["deal_id"] = None  # its deal was not brought over
                names = list(row)
                status = await conn.execute(
                    f"""INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join(f'${i}' for i in range(1, len(names) + 1))})
                        ON CONFLICT DO NOTHING""",
                    *row.values(),
                )
                count += status.endswith(" 1")
            added[table] = count
        for table in SERIAL_TABLES:  # the next check gets the next number
            await conn.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), GREATEST((SELECT COALESCE(MAX(id), 0) FROM {table}), 1))")
    return added


async def main(argv: list[str]) -> None:
    args = [a for a in argv if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    folder = args[0]
    if not os.path.isdir(folder):
        sys.exit(f"No such folder: {folder}")
    await db.connect()
    try:
        planned = await plan_rows(folder)
        missing = False
        for table, rows in planned:
            new_table = any(r.get("_missing_table") for r in rows)
            missing |= new_table
            print(f"  {table:28} {len(rows):6} to add" + ("   (table comes with migration 24)" if new_table else ""))
        if missing:
            print("\nRun python -m app.migrations.run (migration 24) before --apply.")
            return
        if "--apply" not in argv:
            print("\nNothing was changed. Run again with --apply to add these rows.")
            return
        added = await apply(planned)
        print("\nAdded:")
        for table, count in added.items():
            print(f"  {table:28} {count:6}")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
