"""Uploaded files: Supabase Storage when it is set up, the server's disk otherwise."""
import json

import pytest

from app.services import file_storage as fs

URL = "https://proj.supabase.co"


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def supabase(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", URL + "/")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_abc")
    monkeypatch.setenv("SUPABASE_STORAGE_BUCKET", "uploads")


class TestLocalDisk:
    async def test_put_get_delete(self, local):
        path = await fs.put("knowledge/a.pdf", b"%PDF")
        assert not path.startswith(fs.PREFIX)
        assert (local / "knowledge" / "a.pdf").read_bytes() == b"%PDF"
        assert await fs.get(path) == b"%PDF"
        await fs.delete(path)
        assert await fs.get(path) is None

    async def test_supabase_file_without_keys_is_an_error(self, local):
        with pytest.raises(fs.StorageError):
            await fs.get("supabase://uploads/knowledge/a.pdf")


class TestSupabase:
    def test_split(self):
        assert fs.split("supabase://uploads/knowledge/a b.pdf") == ("uploads", "knowledge/a b.pdf")

    def test_headers(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_abc")
        assert fs._headers() == {"apikey": "sb_secret_abc"}
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "eyJhbGciOi.x.y")
        assert fs._headers()["Authorization"] == "Bearer eyJhbGciOi.x.y"

    async def test_put(self, supabase, httpx_mock):
        httpx_mock.add_response(method="POST", url=f"{URL}/storage/v1/object/uploads/knowledge/a.pdf", json={"Key": "x"})
        path = await fs.put("knowledge/a.pdf", b"%PDF")
        assert path == "supabase://uploads/knowledge/a.pdf"
        req = httpx_mock.get_requests()[0]
        assert req.content == b"%PDF" and req.headers["x-upsert"] == "true"
        assert req.headers["content-type"] == "application/pdf" and req.headers["apikey"] == "sb_secret_abc"

    async def test_put_failure(self, supabase, httpx_mock):
        httpx_mock.add_response(method="POST", status_code=403, text="denied")
        with pytest.raises(fs.StorageError):
            await fs.put("knowledge/a.pdf", b"%PDF")

    async def test_get_and_missing(self, supabase, httpx_mock):
        httpx_mock.add_response(method="GET", url=f"{URL}/storage/v1/object/uploads/knowledge/a.pdf", content=b"%PDF")
        assert await fs.get("supabase://uploads/knowledge/a.pdf") == b"%PDF"
        httpx_mock.add_response(method="GET", url=f"{URL}/storage/v1/object/uploads/knowledge/b.pdf", status_code=404)
        assert await fs.get("supabase://uploads/knowledge/b.pdf") is None

    async def test_delete(self, supabase, httpx_mock):
        httpx_mock.add_response(method="DELETE", url=f"{URL}/storage/v1/object/uploads", json=[])
        await fs.delete("supabase://uploads/knowledge/a.pdf")
        assert json.loads(httpx_mock.get_requests()[0].content) == {"prefixes": ["knowledge/a.pdf"]}

    async def test_bucket_created_when_missing(self, supabase, httpx_mock):
        httpx_mock.add_response(method="GET", url=f"{URL}/storage/v1/bucket/uploads", status_code=404)
        httpx_mock.add_response(method="POST", url=f"{URL}/storage/v1/bucket", json={"name": "uploads"})
        assert await fs.ensure_bucket() is True
        body = json.loads(httpx_mock.get_requests()[1].content)
        assert body == {"id": "uploads", "name": "uploads", "public": False}
