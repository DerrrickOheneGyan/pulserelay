import asyncio
import json

import httpx
import pytest

from server.adapters import (
    ADAPTER_REGISTRY,
    PermanentPublishError,
    PublishError,
)


def use_transport(monkeypatch, adapter_name, handler):
    monkeypatch.setattr(ADAPTER_REGISTRY[adapter_name], "transport", httpx.MockTransport(handler))


def publish(name, content="hi", tags=None):
    return asyncio.run(ADAPTER_REGISTRY[name].publish(content, tags or []))


def test_format_text_does_not_duplicate_existing_hashtags():
    adapter = ADAPTER_REGISTRY["mock"]
    assert adapter.format_text("Hello #python", ["Python", "oss"]) == "Hello #python\n\n#oss"
    assert adapter.format_text("Hello", []) == "Hello"


def test_missing_config_is_permanent(monkeypatch):
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)
    with pytest.raises(PermanentPublishError, match="X_BEARER_TOKEN"):
        publish("x")


def test_x_success_and_error_classification(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "tok")
    seen = {}

    def ok(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"data": {"id": "123"}})

    use_transport(monkeypatch, "x", ok)
    assert publish("x", "hello", ["ai"])["id"] == "123"
    assert seen["auth"] == "Bearer tok" and seen["body"] == {"text": "hello\n\n#ai"}

    use_transport(monkeypatch, "x", lambda r: httpx.Response(403, json={"title": "Forbidden"}))
    with pytest.raises(PermanentPublishError):
        publish("x")
    use_transport(monkeypatch, "x", lambda r: httpx.Response(429))
    with pytest.raises(PublishError) as exc:
        publish("x")
    assert not isinstance(exc.value, PermanentPublishError)
    use_transport(monkeypatch, "x", lambda r: httpx.Response(503))
    with pytest.raises(PublishError):
        publish("x")


def test_network_error_is_transient(monkeypatch):
    monkeypatch.setenv("X_BEARER_TOKEN", "tok")

    def boom(request):
        raise httpx.ConnectError("down", request=request)

    use_transport(monkeypatch, "x", boom)
    with pytest.raises(PublishError) as exc:
        publish("x")
    assert not isinstance(exc.value, PermanentPublishError)


def test_discord_disables_mentions(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.test/api/webhooks/1/abc")
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "m1"})

    use_transport(monkeypatch, "discord", handler)
    assert publish("discord", "@everyone hi")["id"] == "m1"
    assert seen["body"]["allowed_mentions"] == {"parse": []}


def test_linkedin_posts_real_request(monkeypatch):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "tok")
    monkeypatch.setenv("LINKEDIN_AUTHOR_URN", "urn:li:person:abc")
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, headers={"x-restli-id": "urn:li:share:9"})

    use_transport(monkeypatch, "linkedin", handler)
    assert publish("linkedin", "hello")["id"] == "urn:li:share:9"
    assert seen["url"].endswith("/v2/ugcPosts")
    assert seen["body"]["author"] == "urn:li:person:abc"
    assert seen["body"]["specificContent"]["com.linkedin.ugc.ShareContent"]["shareCommentary"]["text"] == "hello"


def test_mastodon_uses_idempotency_key(monkeypatch):
    monkeypatch.setenv("MASTODON_BASE_URL", "https://masto.test/")
    monkeypatch.setenv("MASTODON_ACCESS_TOKEN", "tok")
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("idempotency-key")
        return httpx.Response(200, json={"id": "7", "url": "https://masto.test/@me/7"})

    use_transport(monkeypatch, "mastodon", handler)
    result = asyncio.run(ADAPTER_REGISTRY["mastodon"].publish("hi", [], idempotency_key="k1"))
    assert result["id"] == "7" and seen["key"] == "k1"
    assert seen["url"] == "https://masto.test/api/v1/statuses"


def test_bluesky_two_step_flow(monkeypatch):
    monkeypatch.setenv("BLUESKY_HANDLE", "me.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("createSession"):
            return httpx.Response(200, json={"accessJwt": "jwt", "did": "did:plc:abc"})
        body = json.loads(request.content)
        assert request.headers["authorization"] == "Bearer jwt"
        assert body["repo"] == "did:plc:abc" and body["record"]["text"] == "hi"
        return httpx.Response(200, json={"uri": "at://did:plc:abc/app.bsky.feed.post/1"})

    use_transport(monkeypatch, "bluesky", handler)
    assert publish("bluesky", "hi")["uri"].startswith("at://")
    assert [c.rsplit(".", 1)[-1] for c in calls] == ["createSession", "createRecord"]


def test_telegram_sends_message(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "@channel")
    use_transport(monkeypatch, "telegram", lambda r: httpx.Response(200, json={"result": {"message_id": 5}}))
    assert publish("telegram", "hello")["message_id"] == 5


def test_error_messages_do_not_leak_bot_token(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SECRET")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    use_transport(monkeypatch, "telegram", lambda r: httpx.Response(401, json={"description": "Unauthorized"}))
    with pytest.raises(PermanentPublishError) as exc:
        publish("telegram")
    assert "SECRET" not in str(exc.value)
