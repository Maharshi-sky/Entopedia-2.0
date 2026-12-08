"""
Where uploaded files live.

With SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY set: a private Supabase Storage bucket (SUPABASE_STORAGE_BUCKET,
default "uploads"), so every server (local, AWS, Render) reads the same files and a redeploy loses nothing.
Without them: the server's own disk under UPLOAD_DIR, for local development only.

A stored file is known by its storage path:
  supabase://<bucket>/<key>      in Supabase Storage
  anything else                  a path on this server's disk

  python -m app.services.file_storage check            is Storage set up? creates the bucket if it is missing
  python -m app.services.file_storage move-knowledge   copies Knowledge Hub files still on this server's disk to Storage
"""
import asyncio
import mimetypes
import os
import sys
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx

from app.utils.logger import logger

PREFIX = "supabase://"


class StorageError(RuntimeError):
    pass


def _url() -> str:
    """The project URL; a copied API URL ending in /rest/v1 is cut back to it."""
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    return url[: -len("/rest/v1")] if url.endswith("/rest/v1") else url


def _key() -> str:
    return os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""


def bucket() -> str:
    return os.getenv("SUPABASE_STORAGE_BUCKET") or "uploads"


def configured() -> bool:
    return bool(_url() and _key())


def _headers(extra: Optional[dict] = None) -> dict:
    key = _key()
    headers = {"apikey": key}
    if key.startswith("eyJ"):  # a legacy JWT service_role key also goes as a bearer token; new sb_secret_ keys do not
        headers["Authorization"] = f"Bearer {key}"
    return {**headers, **(extra or {})}


def _object_url(bucket_name: str, key: str) -> str:
    return f"{_url()}/storage/v1/object/{bucket_name}/{quote(key)}"


def split(storage_path: str) -> tuple[str, str]:
    """supabase://bucket/key -> (bucket, key)."""
    rest = storage_path[len(PREFIX):]
    bucket_name, _, key = rest.partition("/")
    return bucket_name, key


def _local_root() -> Path:
    return Path(os.getenv("UPLOAD_DIR") or "./uploads")


async def ensure_bucket() -> bool:
    """Creates the private bucket if it does not exist. Returns True when it was created."""
    async with httpx.AsyncClient(timeout=30) as client:
        res = await client.get(f"{_url()}/storage/v1/bucket/{bucket()}", headers=_headers())
        if res.status_code == 200:
            return False
        res = await client.post(
            f"{_url()}/storage/v1/bucket", headers=_headers(),
            json={"id": bucket(), "name": bucket(), "public": False},
        )
    if res.status_code >= 400 and "already exists" not in res.text.lower():
        raise StorageError(f"could not create the bucket {bucket()!r}: HTTP {res.status_code} {res.text[:200]}")
    return True


async def put(key: str, data: bytes, content_type: Optional[str] = None) -> str:
    """Stores the file under `key` (e.g. knowledge/<id>.pdf) and returns its storage path."""
    if not configured():
        path = _local_root() / key
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        return str(path)
    content_type = content_type or mimetypes.guess_type(key)[0] or "application/octet-stream"
    async with httpx.AsyncClient(timeout=120) as client:
        res = await client.post(
            _object_url(bucket(), key), content=data,
            headers=_headers({"Content-Type": content_type, "x-upsert": "true"}),
        )
    if res.status_code >= 400:
        raise StorageError(f"upload failed: HTTP {res.status_code} {res.text[:200]}")
    return f"{PREFIX}{bucket()}/{key}"


async def get(storage_path: str) -> Optional[bytes]:
    """The file's bytes, or None when it is not there."""
    if not storage_path.startswith(PREFIX):
        path = Path(storage_path)
        return await asyncio.to_thread(path.read_bytes) if path.is_file() else None
    if not configured():
        raise StorageError("this file is in Supabase Storage, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY are not set")
    bucket_name, key = split(storage_path)
    async with httpx.AsyncClient(timeout=120) as client:
        res = await client.get(_object_url(bucket_name, key), headers=_headers())
    if res.status_code in (400, 404):
        return None
    if res.status_code >= 400:
        raise StorageError(f"download failed: HTTP {res.status_code} {res.text[:200]}")
    return res.content


async def delete(storage_path: str) -> None:
    """Removes the file; a file already gone is fine."""
    if not storage_path.startswith(PREFIX):
        Path(storage_path).unlink(missing_ok=True)
        return
    if not configured():
        logger.warning(f"Storage: cannot remove {storage_path}, Supabase Storage is not set up here")
        return
    bucket_name, key = split(storage_path)
    async with httpx.AsyncClient(timeout=30) as client:
        res = await client.request(
            "DELETE", f"{_url()}/storage/v1/object/{bucket_name}", headers=_headers(), json={"prefixes": [key]},
        )
    if res.status_code >= 400:
        logger.warning(f"Storage: could not remove {storage_path}: HTTP {res.status_code}")


# ── Command line ────────────────────────────────────────────────────────────

async def _check() -> None:
    if not configured():
        print("Supabase Storage is not set up: add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY to Backend/.env")
        sys.exit(1)
    if _key().startswith("sb_publishable_"):
        print("SUPABASE_SERVICE_ROLE_KEY is the publishable (public) key. Use the secret key (sb_secret_...) or the "
              "legacy service_role key: Supabase dashboard > Project Settings > API Keys.")
        sys.exit(1)
    created = await ensure_bucket()
    print(f"Bucket {bucket()!r} {'created (private)' if created else 'is there'}.")
    path = await put("_check/hello.txt", b"hello", "text/plain")
    back = await get(path)
    await delete(path)
    print("Upload, download and delete work." if back == b"hello" else "Upload worked but the download did not match.")


async def _move_knowledge() -> None:
    from app.db.connection import db

    if not configured():
        print("Supabase Storage is not set up: add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY to Backend/.env")
        sys.exit(1)
    await ensure_bucket()
    await db.connect()
    try:
        rows = await db.query_many(
            f"SELECT id::text AS id, filename, file_type, storage_path FROM knowledge_documents "
            f"WHERE storage_path NOT LIKE '{PREFIX}%' ORDER BY created_at"
        )
        moved = missing = 0
        for r in rows:
            data = await get(r["storage_path"])
            if data is None:
                missing += 1
                print(f"  not on this server: {r['filename']}  ({r['storage_path']})")
                continue
            new_path = await put(f"knowledge/{r['id']}.{r['file_type']}", data)
            await db.execute("UPDATE knowledge_documents SET storage_path = $2 WHERE id::text = $1", [r["id"], new_path])
            moved += 1
            print(f"  moved: {r['filename']}")
        print(f"{moved} moved to Storage, {missing} not on this server's disk (run this where they were uploaded).")
        print("The copies on disk were left in place; remove them once the app works from Storage.")
    finally:
        await db.close()


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "check":
        asyncio.run(_check())
    elif command == "move-knowledge":
        asyncio.run(_move_knowledge())
    else:
        print(__doc__)
