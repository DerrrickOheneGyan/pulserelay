"""Small Python client for the PulseRelay server API."""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

load_dotenv()


class PulseRelayError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def _format_detail(detail: Any) -> str:
    if isinstance(detail, list):
        parts = []
        for item in detail:
            if isinstance(item, dict) and "msg" in item:
                loc = ".".join(str(x) for x in item.get("loc", []) if x != "body")
                parts.append(f"{loc}: {item['msg']}" if loc else item["msg"])
            else:
                parts.append(str(item))
        return "; ".join(parts)
    return str(detail)


class PulseRelayClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 10.0,
        http: Optional[httpx.Client] = None,
    ):
        self.base_url = (base_url or os.getenv("PULSERELAY_SERVER_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.api_key = api_key or os.getenv("PULSERELAY_API_KEY", "change-me-to-a-strong-secret")
        self._http = http or httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "PulseRelayClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"X-API-Key": self.api_key}
        try:
            resp = self._http.request(method, url, headers=headers, **kwargs)
        except httpx.ConnectError as exc:
            raise PulseRelayError(f"Cannot reach PulseRelay server at {self.base_url}. Is it running?") from exc
        except httpx.TimeoutException as exc:
            raise PulseRelayError(f"Request to {self.base_url} timed out.") from exc
        if resp.status_code >= 400:
            try:
                detail = _format_detail(resp.json().get("detail", resp.text))
            except ValueError:
                detail = resp.text[:200]
            raise PulseRelayError(f"{resp.status_code}: {detail}", status_code=resp.status_code)
        return resp.json()

    # ---- API ------------------------------------------------------------
    def health(self) -> Dict[str, Any]:
        return self._request("GET", "/health")

    def platforms(self) -> List[Dict[str, Any]]:
        return self._request("GET", "/api/v1/platforms")

    def stats(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/stats")

    def schedule(
        self,
        content: str,
        platforms: List[str],
        scheduled_at: str,
        tags: Optional[List[str]] = None,
        recurrence: str = "none",
    ) -> Dict[str, Any]:
        payload = {
            "content": content,
            "platforms": platforms,
            "scheduled_at": scheduled_at,
            "tags": tags or [],
            "recurrence": recurrence,
        }
        return self._request("POST", "/api/v1/posts", json=payload)

    def list_posts(self, status: Optional[str] = None, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"limit": limit, "offset": offset}
        if status:
            params["status_filter"] = status
        return self._request("GET", "/api/v1/posts", params=params)

    def get_post(self, post_id: int) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/posts/{post_id}")

    def edit_post(self, post_id: int, **changes: Any) -> Dict[str, Any]:
        return self._request("PATCH", f"/api/v1/posts/{post_id}", json=changes)

    def trigger(self, post_id: int) -> Dict[str, Any]:
        return self._request("POST", f"/api/v1/posts/{post_id}/trigger")

    def cancel(self, post_id: int) -> Dict[str, Any]:
        return self._request("DELETE", f"/api/v1/posts/{post_id}")
