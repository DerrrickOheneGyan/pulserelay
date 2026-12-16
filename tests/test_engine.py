import asyncio

from server import database as db
from server import main as server_main
from server.adapters import ADAPTER_REGISTRY, PublishError, SocialAdapter
from tests.conftest import HEADERS


def trigger(client, post_id):
    resp = client.post(f"/api/v1/posts/{post_id}/trigger", headers=HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_transient_failure_retries_then_fails_then_can_be_retried(client, make_post):
    post = make_post("flaky [fail]")

    first = trigger(client, post["id"])
    assert first["status"] == "scheduled"  # will be retried
    assert first["attempts"] == 1 and first["next_attempt_at"]
    assert first["deliveries"]["mock"]["status"] == "retrying"

    trigger(client, post["id"])
    third = trigger(client, post["id"])
    assert third["status"] == "failed"
    assert "simulated transient failure" in third["last_error"]

    # Fix the content, then retry a failed post from scratch via trigger
    client.patch(f"/api/v1/posts/{post['id']}", headers=HEADERS, json={"content": "fixed"})
    assert client.post(f"/api/v1/posts/{post['id']}/trigger", headers=HEADERS).json()["status"] == "published"


def test_failed_post_trigger_resets_attempt_counter(client, make_post):
    post = make_post("flaky [fail]")
    for _ in range(3):
        trigger(client, post["id"])
    assert client.get(f"/api/v1/posts/{post['id']}", headers=HEADERS).json()["status"] == "failed"
    again = trigger(client, post["id"])
    assert again["status"] == "scheduled"  # got a fresh retry budget
    assert again["deliveries"]["mock"]["attempts"] == 1


def test_permanent_failure_is_not_retried(client, make_post):
    post = make_post("nope [reject]")
    result = trigger(client, post["id"])
    assert result["status"] == "failed"
    assert result["deliveries"]["mock"]["attempts"] == 1


def test_partial_failure_never_reposts_to_successful_platforms(client, make_post, monkeypatch):
    class Counting(SocialAdapter):
        name = "mock"
        calls = 0

        async def publish(self, content, tags, idempotency_key=None):
            Counting.calls += 1
            return {"ok": True}

    class FailOnce(SocialAdapter):
        name = "discord"
        calls = 0

        async def publish(self, content, tags, idempotency_key=None):
            FailOnce.calls += 1
            if FailOnce.calls == 1:
                raise PublishError("temporary outage")
            return {"ok": True}

    monkeypatch.setitem(ADAPTER_REGISTRY, "mock", Counting())
    monkeypatch.setitem(ADAPTER_REGISTRY, "discord", FailOnce())

    post = make_post("hello both", platforms=["mock", "discord"])
    first = trigger(client, post["id"])
    assert first["status"] == "scheduled"
    assert first["deliveries"]["mock"]["status"] == "delivered"
    assert first["deliveries"]["discord"]["status"] == "retrying"

    second = trigger(client, post["id"])
    assert second["status"] == "published"
    assert Counting.calls == 1  # not duplicated
    assert FailOnce.calls == 2


def test_unknown_platform_in_db_fails_cleanly(client, make_post):
    post = make_post("x")
    db.update_post(post["id"], platforms=["myspace"])
    result = trigger(client, post["id"])
    assert result["status"] == "failed" and "Unknown platform" in result["last_error"]


def test_recurring_post_queues_next_occurrence(client, make_post):
    post = make_post("daily tip", recurrence="daily")
    assert trigger(client, post["id"])["status"] == "published"
    posts = client.get("/api/v1/posts", params={"status_filter": "scheduled"}, headers=HEADERS).json()
    assert len(posts) == 1
    nxt = posts[0]
    assert nxt["id"] != post["id"] and nxt["recurrence"] == "daily" and nxt["content"] == "daily tip"
    assert nxt["scheduled_at"] > db.utcnow_iso()


def test_background_worker_publishes_due_posts_and_respects_backoff(client, make_post):
    due = make_post("due now")
    flaky = make_post("flaky [fail]")

    asyncio.run(server_main.process_due_queue())
    assert client.get(f"/api/v1/posts/{due['id']}", headers=HEADERS).json()["status"] == "published"
    after_first = client.get(f"/api/v1/posts/{flaky['id']}", headers=HEADERS).json()
    assert after_first["attempts"] == 1

    # Backoff window has not elapsed, so a second sweep must not touch it
    asyncio.run(server_main.process_due_queue())
    assert client.get(f"/api/v1/posts/{flaky['id']}", headers=HEADERS).json()["attempts"] == 1


def test_old_database_is_migrated(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE posts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, platforms TEXT NOT NULL,"
        " scheduled_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'scheduled', tags TEXT NOT NULL DEFAULT '[]',"
        " attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, created_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO posts (content, platforms, scheduled_at, created_at) VALUES ('old', '[\"mock\"]', '2020-01-01T00:00:00+00:00', 'x')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("PULSERELAY_DB_PATH", str(path))
    db.init_db()
    post = db.get_post(1)
    assert post["deliveries"] == {} and post["recurrence"] == "none"
