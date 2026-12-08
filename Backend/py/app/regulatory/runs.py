"""
A check's progress row (reg_ingredient_runs, reg_radar_runs), shared by Ingredients Watch and Registration Radar.

The run is held in memory while it works and written back after every step ("countries.IN.status" style keys set
nested values in the JSON columns), so the page can show progress. Countries are checked side by side; a lock per
run keeps the writes in order, so an older state never overwrites a newer one.

Only one run per table may be 'running' (a unique index on the running row); starting a second raises
CheckRunning with the running one.
"""
import asyncio
from datetime import UTC, datetime
from typing import Any, Optional

import asyncpg

from app.db.connection import db

STALE_MINUTES = 30
TABLES = ("reg_ingredient_runs", "reg_radar_runs")
# Columns a run writes back (the rest are set once, on insert).
_WRITTEN = ("status", "countries", "patents", "ingredients", "added", "changes", "notified", "error", "finished_at")


class CheckRunning(RuntimeError):
    def __init__(self, message: str, run: Optional[dict]):
        super().__init__(message)
        self.run = run


def _table(table: str) -> str:
    if table not in TABLES:
        raise ValueError(f"unknown run table {table}")
    return table


async def latest(table: str) -> Optional[dict]:
    return await db.query_one(f"SELECT * FROM {_table(table)} ORDER BY id DESC LIMIT 1")


async def close_stale(table: str) -> None:
    """A run whose server stopped (no progress for STALE_MINUTES) is marked failed, so a new one can start."""
    await db.execute(
        f"""UPDATE {_table(table)} SET status = 'failed', finished_at = NOW(), error = 'Stopped (the API restarted)'
             WHERE status = 'running' AND heartbeat_at < NOW() - make_interval(mins => $1)""",
        [STALE_MINUTES],
    )


class Run:
    def __init__(self, table: str, row: dict):
        self.table = _table(table)
        self.id: int = row["id"]
        self.data: dict[str, Any] = dict(row)
        self._lock = asyncio.Lock()

    @classmethod
    async def start(cls, table: str, user_id: Optional[str], busy_message: str, **fields) -> "Run":
        """Inserts a running row; CheckRunning when one is already running."""
        await close_stale(table)
        columns = ["status", "started_by", *fields]
        values = ["running", user_id, *fields.values()]
        placeholders = ", ".join(f"${i}" for i in range(1, len(values) + 1))
        try:
            row = await db.query_one(
                f"""INSERT INTO {_table(table)} ({', '.join(columns)}, started_at, heartbeat_at)
                    VALUES ({placeholders}, NOW(), NOW()) RETURNING *""",
                values,
            )
        except asyncpg.UniqueViolationError:
            running = await db.query_one(f"SELECT * FROM {_table(table)} WHERE status = 'running' LIMIT 1")
            raise CheckRunning(busy_message, running)
        return cls(table, row)

    def get(self, path: str) -> Any:
        value: Any = self.data
        for part in path.split("."):
            value = (value or {}).get(part) if isinstance(value, dict) else None
        return value

    async def set(self, **fields) -> None:
        """Sets values ("countries.IN.status" sets a nested one) and writes the run back."""
        async with self._lock:
            for path, value in fields.items():
                parts = path.split(".")
                target = self.data
                for part in parts[:-1]:
                    if not isinstance(target.get(part), dict):
                        target[part] = {}
                    target = target[part]
                target[parts[-1]] = value
            columns = [c for c in _WRITTEN if c in self.data]
            sets = ", ".join(f"{c} = ${i}" for i, c in enumerate(columns, 2))
            await db.execute(f"UPDATE {self.table} SET {sets}, heartbeat_at = NOW() WHERE id = $1",
                             [self.id, *(self.data[c] for c in columns)])

    async def finish(self, status: str, **fields) -> None:
        await self.set(status=status, finished_at=datetime.now(UTC), **fields)
