import os

# Must be set before the server package is imported.
os.environ["PULSERELAY_API_KEY"] = "test-secret"
os.environ["PULSERELAY_POLL_SECONDS"] = "3600"  # keep the background worker out of the way
os.environ["PULSERELAY_MAX_RETRIES"] = "3"
os.environ["PULSERELAY_RETRY_BASE_SECONDS"] = "30"

import pytest
from fastapi.testclient import TestClient

HEADERS = {"X-API-Key": "test-secret"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    # A file DB: every sqlite3 connection to ":memory:" would be a separate empty DB.
    monkeypatch.setenv("PULSERELAY_DB_PATH", str(tmp_path / "test.db"))
    from server.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture()
def make_post(client):
    from datetime import datetime, timezone

    def _make(content="hello world", platforms=("mock",), **extra):
        body = {
            "content": content,
            "platforms": list(platforms),
            "scheduled_at": datetime.now(timezone.utc).isoformat(),
            **extra,
        }
        resp = client.post("/api/v1/posts", headers=HEADERS, json=body)
        assert resp.status_code == 201, resp.text
        return resp.json()

    return _make
