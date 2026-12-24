import os

import pytest

DB_URL = os.environ.get("SAHAYAK_TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/helpdesk")


def _db_available() -> bool:
    import asyncio

    import asyncpg

    async def ping():
        c = await asyncpg.connect(DB_URL, timeout=3)
        await c.close()

    try:
        asyncio.run(ping())
        return True
    except Exception:
        return False


needs_db = pytest.mark.skipif(not _db_available(), reason="Postgres with pgvector not reachable")


@pytest.fixture
def client():
    """Full app (offline LLM, real Postgres, real MCP server subprocess)."""
    os.environ["SAHAYAK_DATABASE_URL"] = DB_URL
    os.environ["SAHAYAK_MODE"] = "offline"
    os.environ["SAHAYAK_REQUESTS_PER_IP_PER_MINUTE"] = "1000"
    from app.config import get_settings
    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()


def login(client, emp="E1001"):
    r = client.post("/api/login", json={"employee_id": emp})
    assert r.status_code == 200
    return r.json()
