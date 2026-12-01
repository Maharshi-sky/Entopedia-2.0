"""The bell: the signed-in user's own notifications."""
from fastapi import APIRouter, Depends, HTTPException

from app.db.connection import db
from app.middleware.auth import AuthUser, get_current_user

router = APIRouter()


@router.get("")
@router.get("/")
async def list_notifications(limit: int = 20, user: AuthUser = Depends(get_current_user)):
    rows = await db.query_many(
        """SELECT id, type, title, message, severity, source_module, data, read, created_at
             FROM notifications WHERE user_id = $1 ORDER BY created_at DESC LIMIT $2""",
        [user.id, max(1, min(50, limit))],
    )
    unread = await db.query_one("SELECT count(*) AS n FROM notifications WHERE user_id = $1 AND NOT read", [user.id])
    return {"data": rows, "unread": int(unread["n"])}


@router.post("/read-all")
async def read_all(user: AuthUser = Depends(get_current_user)):
    await db.execute("UPDATE notifications SET read = TRUE WHERE user_id = $1 AND NOT read", [user.id])
    return {"ok": True}


@router.post("/{notification_id}/read")
async def read_one(notification_id: str, user: AuthUser = Depends(get_current_user)):
    try:
        row = await db.query_one(
            "UPDATE notifications SET read = TRUE WHERE id = $1::uuid AND user_id = $2 RETURNING id", [notification_id, user.id]
        )
    except Exception:  # noqa: BLE001 -- not a uuid
        row = None
    if not row:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"ok": True}
