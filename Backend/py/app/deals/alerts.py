"""Competitor deal alerts: when a deal involving a competitor is found (or added by an admin), everyone who can
open Deals & Investments gets a notification in the bell. Only recent deals alert (old news found by a first
refresh would flood the bell), and each user is told about a deal once.
"""
import re
from datetime import date, timedelta
from typing import Optional

from app.db.connection import db
from app.utils.logger import logger

RECENT_DAYS = 30

# Competitor groups and the names (companies and their pest-control brands) that point to them.
WATCHED: dict[str, list[str]] = {
    "Godrej Consumer Products": ["godrej consumer", "gcpl", "good knight", "goodknight", "godrej hit"],
    "Reckitt": ["reckitt", "mortein"],
    "SC Johnson": ["sc johnson", "s c johnson", "s.c. johnson", "johnson wax", "baygon"],
    "Jyothy Labs": ["jyothy", "maxo"],
    "Dabur": ["dabur", "odomos"],
    "Spectrum Brands": ["spectrum brands", "hot shot", "spectracide"],
}
_PATTERNS = {group: re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b", re.I) for group, names in WATCHED.items()}


def watched_groups(company: str, counterparties: list[str], headline: str) -> list[str]:
    text = " | ".join([company or "", *(counterparties or []), headline or ""])
    return [g for g, pattern in _PATTERNS.items() if pattern.search(text)]


async def _recipients() -> list[str]:
    rows = await db.query_many(
        """SELECT DISTINCT u.id FROM users u
             LEFT JOIN module_access ma ON ma.user_id = u.id AND ma.access_level <> 'none'
             LEFT JOIN modules m ON m.id = ma.module_id
            WHERE u.is_active AND u.deleted_at IS NULL AND (u.role = 'admin' OR m.slug = 'deals-investments')""",
        [],
    )
    return [str(r["id"]) for r in rows]


async def alert_deal(deal: dict, today: Optional[date] = None) -> int:
    """Notify about a deal if a competitor is in it and it is recent. Returns how many users were told."""
    deal_date = deal.get("deal_date")
    if isinstance(deal_date, str):
        deal_date = date.fromisoformat(deal_date[:10])
    if not deal_date or deal_date < (today or date.today()) - timedelta(days=RECENT_DAYS):
        return 0
    groups = watched_groups(deal.get("company") or "", deal.get("counterparties") or [], deal.get("headline") or "")
    if not groups:
        return 0
    title = f"{' & '.join(groups)}: {deal.get('deal_type', 'deal').lower()}"
    data = {"deal_id": str(deal["id"]), "groups": groups, "link": "/deals-investments"}
    told = 0
    for user_id in await _recipients():
        try:
            result = await db.execute(
                """INSERT INTO notifications (user_id, type, title, message, severity, source_module, data, read, created_at)
                   VALUES ($1, 'competitor_deal', $2, $3, 'high', 'deals-investments', $4, FALSE, NOW())
                   ON CONFLICT DO NOTHING""",
                [user_id, title[:255], deal.get("headline") or "", data],
            )
            told += result.endswith(" 1")
        except Exception as error:  # noqa: BLE001 -- an alert must never break saving a deal
            logger.warning(f"Deals: alert for {user_id} failed: {error}")
    return told


async def alert_deal_id(deal_id: str) -> int:
    deal = await db.query_one(
        "SELECT id, deal_date, deal_type, company, counterparties, headline FROM deals WHERE id = $1 AND NOT dismissed",
        [deal_id],
    )
    return await alert_deal(deal) if deal else 0
