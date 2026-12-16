"""Pluggable platform adapters.

To add a platform: subclass ``SocialAdapter``, set ``name`` / ``max_length`` /
``required_env``, implement ``publish`` and register it in ``ADAPTER_REGISTRY``
(also add it to ``Platform`` in ``server/models.py``).

Error contract used by the retry engine:
  * ``PublishError``          -> transient (network, 429, 5xx): retried with backoff
  * ``PermanentPublishError`` -> will not succeed on retry (bad credentials,
                                 4xx rejection, missing config): marked failed now
"""
from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import httpx


class PublishError(Exception):
    """Transient delivery failure; safe to retry."""


class PermanentPublishError(PublishError):
    """Delivery failure that retrying will not fix."""


class SocialAdapter(ABC):
    name: str = ""
    max_length: Optional[int] = None
    required_env: tuple = ()
    # Injectable for tests (httpx.MockTransport); None uses the real network.
    transport: Optional[httpx.AsyncBaseTransport] = None

    # ---- configuration / formatting -------------------------------------
    def is_configured(self) -> bool:
        return all(os.getenv(var) for var in self.required_env)

    def _require_config(self) -> None:
        missing = [v for v in self.required_env if not os.getenv(v)]
        if missing:
            raise PermanentPublishError(f"Missing server configuration: {', '.join(missing)}")

    def format_text(self, content: str, tags: List[str]) -> str:
        """Append hashtags that are not already present in the content."""
        present = {m.lower() for m in re.findall(r"#(\w+)", content)}
        extra = [f"#{t}" for t in tags if t.lower() not in present]
        return f"{content}\n\n{' '.join(extra)}" if extra else content

    def validate(self, content: str, tags: List[str]) -> Optional[str]:
        """Return an error message if the formatted post can't be published here."""
        if self.max_length is None:
            return None
        length = len(self.format_text(content, tags))
        if length > self.max_length:
            return f"post is {length} characters (limit {self.max_length})"
        return None

    # ---- HTTP helper ----------------------------------------------------
    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self.transport) as client:
                resp = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            raise PublishError(f"{self.name}: network error ({type(exc).__name__})") from exc
        if resp.status_code >= 400:
            msg = f"{self.name}: API returned {resp.status_code}: {resp.text[:200]}"
            if resp.status_code == 429 or resp.status_code >= 500:
                raise PublishError(msg)
            raise PermanentPublishError(msg)
        return resp

    @abstractmethod
    async def publish(self, content: str, tags: List[str], idempotency_key: Optional[str] = None) -> Dict[str, Any]:
        """Publish and return a small JSON-serialisable receipt."""
        raise NotImplementedError


class MockAdapter(SocialAdapter):
    """Safe local adapter for testing workflows without credentials.

    Include ``[fail]`` in the content to simulate a transient error, or
    ``[reject]`` to simulate a permanent one.
    """

    name = "mock"

    async def publish(self, content, tags, idempotency_key=None):
        if "[reject]" in content:
            raise PermanentPublishError("mock: rejected by platform")
        if "[fail]" in content:
            raise PublishError("mock: simulated transient failure")
        return {"platform": "mock", "preview": content[:60], "tags": tags}


class DiscordWebhookAdapter(SocialAdapter):
    name = "discord"
    max_length = 2000
    required_env = ("DISCORD_WEBHOOK_URL",)

    async def publish(self, content, tags, idempotency_key=None):
        self._require_config()
        resp = await self._request(
            "POST",
            os.environ["DISCORD_WEBHOOK_URL"],
            params={"wait": "true"},
            # Never let post text ping @everyone / roles / users.
            json={"content": self.format_text(content, tags), "allowed_mentions": {"parse": []}},
        )
        return {"platform": "discord", "id": resp.json().get("id")}


class XAdapter(SocialAdapter):
    """X API v2. X_BEARER_TOKEN must be an OAuth 2.0 *user-context* access token
    with the ``tweet.write`` scope (an app-only bearer token cannot post)."""

    name = "x"
    max_length = 280
    required_env = ("X_BEARER_TOKEN",)

    async def publish(self, content, tags, idempotency_key=None):
        self._require_config()
        resp = await self._request(
            "POST",
            "https://api.x.com/2/tweets",
            headers={"Authorization": f"Bearer {os.environ['X_BEARER_TOKEN']}"},
            json={"text": self.format_text(content, tags)},
        )
        return {"platform": "x", "id": resp.json().get("data", {}).get("id")}


class LinkedInAdapter(SocialAdapter):
    """LinkedIn UGC Posts API. Needs a token with ``w_member_social`` and the
    author URN (e.g. ``urn:li:person:AbC123``) of the posting member."""

    name = "linkedin"
    max_length = 3000
    required_env = ("LINKEDIN_ACCESS_TOKEN", "LINKEDIN_AUTHOR_URN")

    async def publish(self, content, tags, idempotency_key=None):
        self._require_config()
        body = {
            "author": os.environ["LINKEDIN_AUTHOR_URN"],
            "lifecycleState": "PUBLISHED",
            "specificContent": {
                "com.linkedin.ugc.ShareContent": {
                    "shareCommentary": {"text": self.format_text(content, tags)},
                    "shareMediaCategory": "NONE",
                }
            },
            "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"},
        }
        resp = await self._request(
            "POST",
            "https://api.linkedin.com/v2/ugcPosts",
            headers={
                "Authorization": f"Bearer {os.environ['LINKEDIN_ACCESS_TOKEN']}",
                "X-Restli-Protocol-Version": "2.0.0",
            },
            json=body,
        )
        return {"platform": "linkedin", "id": resp.headers.get("x-restli-id")}


class MastodonAdapter(SocialAdapter):
    name = "mastodon"
    max_length = 500  # default instance limit; some instances allow more
    required_env = ("MASTODON_BASE_URL", "MASTODON_ACCESS_TOKEN")

    async def publish(self, content, tags, idempotency_key=None):
        self._require_config()
        headers = {"Authorization": f"Bearer {os.environ['MASTODON_ACCESS_TOKEN']}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        base = os.environ["MASTODON_BASE_URL"].rstrip("/")
        resp = await self._request(
            "POST", f"{base}/api/v1/statuses", headers=headers, json={"status": self.format_text(content, tags)}
        )
        data = resp.json()
        return {"platform": "mastodon", "id": data.get("id"), "url": data.get("url")}


class BlueskyAdapter(SocialAdapter):
    """Bluesky via AT Protocol. Use an *app password*, never your main password."""

    name = "bluesky"
    max_length = 300
    required_env = ("BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD")

    async def publish(self, content, tags, idempotency_key=None):
        from datetime import datetime, timezone

        self._require_config()
        pds = os.getenv("BLUESKY_PDS_URL", "https://bsky.social").rstrip("/")
        session = (
            await self._request(
                "POST",
                f"{pds}/xrpc/com.atproto.server.createSession",
                json={"identifier": os.environ["BLUESKY_HANDLE"], "password": os.environ["BLUESKY_APP_PASSWORD"]},
            )
        ).json()
        record = {
            "$type": "app.bsky.feed.post",
            "text": self.format_text(content, tags),
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        resp = await self._request(
            "POST",
            f"{pds}/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {session['accessJwt']}"},
            json={"repo": session["did"], "collection": "app.bsky.feed.post", "record": record},
        )
        return {"platform": "bluesky", "uri": resp.json().get("uri")}


class TelegramAdapter(SocialAdapter):
    name = "telegram"
    max_length = 4096
    required_env = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

    async def publish(self, content, tags, idempotency_key=None):
        self._require_config()
        resp = await self._request(
            "POST",
            f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
            json={
                "chat_id": os.environ["TELEGRAM_CHAT_ID"],
                "text": self.format_text(content, tags),
                "disable_web_page_preview": False,
            },
        )
        return {"platform": "telegram", "message_id": resp.json().get("result", {}).get("message_id")}


ADAPTER_REGISTRY: Dict[str, SocialAdapter] = {
    a.name: a
    for a in (
        MockAdapter(),
        DiscordWebhookAdapter(),
        XAdapter(),
        LinkedInAdapter(),
        MastodonAdapter(),
        BlueskyAdapter(),
        TelegramAdapter(),
    )
}
