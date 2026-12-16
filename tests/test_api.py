from datetime import datetime, timedelta, timezone

from tests.conftest import HEADERS


def test_schedule_and_trigger_post(client, make_post):
    post = make_post("Shipping open-source client-server automation!", tags=["opensource", "automation"])
    resp = client.post(f"/api/v1/posts/{post['id']}/trigger", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "published"
    assert body["published_at"]
    assert body["deliveries"]["mock"]["status"] == "delivered"


def test_auth_required(client):
    assert client.get("/api/v1/posts").status_code == 401
    assert client.get("/api/v1/posts", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/health").status_code == 200  # health is public


def test_naive_datetime_is_treated_as_utc(client):
    resp = client.post(
        "/api/v1/posts", headers=HEADERS,
        json={"content": "x", "platforms": ["mock"], "scheduled_at": "2030-01-01T10:00:00"},
    )
    assert resp.status_code == 201
    assert resp.json()["scheduled_at"] == "2030-01-01T10:00:00+00:00"


def test_tags_are_normalised_and_platforms_deduped(client, make_post):
    post = make_post(platforms=["mock", "mock"], tags=["#Python", "python", " open source!", ""])
    assert post["platforms"] == ["mock"]
    assert post["tags"] == ["Python", "opensource"]


def test_blank_content_rejected(client):
    resp = client.post(
        "/api/v1/posts", headers=HEADERS,
        json={"content": "   ", "platforms": ["mock"], "scheduled_at": "2030-01-01T10:00:00Z"},
    )
    assert resp.status_code == 422


def test_platform_length_limit_enforced(client):
    resp = client.post(
        "/api/v1/posts", headers=HEADERS,
        json={"content": "a" * 281, "platforms": ["x", "mock"], "scheduled_at": "2030-01-01T10:00:00Z"},
    )
    assert resp.status_code == 422
    assert "x:" in str(resp.json()["detail"])


def test_get_list_and_filter(client, make_post):
    a, b = make_post("one"), make_post("two")
    client.post(f"/api/v1/posts/{a['id']}/trigger", headers=HEADERS)
    assert client.get(f"/api/v1/posts/{b['id']}", headers=HEADERS).json()["content"] == "two"
    published = client.get("/api/v1/posts", params={"status_filter": "published"}, headers=HEADERS).json()
    assert [p["id"] for p in published] == [a["id"]]
    assert len(client.get("/api/v1/posts", params={"limit": 1}, headers=HEADERS).json()) == 1
    assert client.get("/api/v1/posts/999", headers=HEADERS).status_code == 404


def test_cancel_rules(client, make_post):
    a, b = make_post("cancel me"), make_post("publish me")
    assert client.delete(f"/api/v1/posts/{a['id']}", headers=HEADERS).json()["status"] == "cancelled"
    # cancelled posts cannot be triggered
    assert client.post(f"/api/v1/posts/{a['id']}/trigger", headers=HEADERS).status_code == 409
    client.post(f"/api/v1/posts/{b['id']}/trigger", headers=HEADERS)
    # published posts can neither be cancelled nor re-published
    assert client.delete(f"/api/v1/posts/{b['id']}", headers=HEADERS).status_code == 409
    assert client.post(f"/api/v1/posts/{b['id']}/trigger", headers=HEADERS).status_code == 409
    assert client.delete("/api/v1/posts/999", headers=HEADERS).status_code == 404


def test_edit_and_reschedule(client, make_post):
    post = make_post("draft")
    new_time = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
    resp = client.patch(
        f"/api/v1/posts/{post['id']}", headers=HEADERS,
        json={"content": "final copy", "scheduled_at": new_time.isoformat(), "tags": ["launch"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["content"] == "final copy"
    assert body["scheduled_at"] == new_time.isoformat()
    assert body["tags"] == ["launch"]
    assert client.patch(f"/api/v1/posts/{post['id']}", headers=HEADERS, json={}).status_code == 422
    assert client.patch(f"/api/v1/posts/{post['id']}", headers=HEADERS, json={"content": None}).status_code == 422

    client.post(f"/api/v1/posts/{post['id']}/trigger", headers=HEADERS)
    assert client.patch(f"/api/v1/posts/{post['id']}", headers=HEADERS, json={"content": "late"}).status_code == 409


def test_edit_revalidates_length(client, make_post):
    post = make_post("short", platforms=["mock"])
    resp = client.patch(f"/api/v1/posts/{post['id']}", headers=HEADERS, json={"platforms": ["x"], "content": "b" * 300})
    assert resp.status_code == 422


def test_platforms_and_stats(client, make_post):
    platforms = {p["name"]: p for p in client.get("/api/v1/platforms", headers=HEADERS).json()}
    assert {"mock", "x", "linkedin", "discord", "mastodon", "bluesky", "telegram"} <= set(platforms)
    assert platforms["mock"]["configured"] is True
    make_post("a")
    stats = client.get("/api/v1/stats", headers=HEADERS).json()
    assert stats["counts"]["scheduled"] == 1 and stats["total"] == 1 and stats["next_scheduled_at"]


def test_health_reports_worker(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["worker_running"] is True
