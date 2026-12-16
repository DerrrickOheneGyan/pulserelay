"""Runtime configuration, read from environment variables at call time."""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

VERSION = "0.2.0"
DEFAULT_API_KEY = "change-me-to-a-strong-secret"


def api_key() -> str:
    return os.getenv("PULSERELAY_API_KEY", DEFAULT_API_KEY)


def db_path() -> str:
    return os.getenv("PULSERELAY_DB_PATH", "pulserelay.db")


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def max_retries() -> int:
    """Max delivery attempts per platform before it is marked failed."""
    return max(1, _int_env("PULSERELAY_MAX_RETRIES", 3))


def retry_base_seconds() -> int:
    """Backoff base: delay = base * 2^(attempt-1)."""
    return max(1, _int_env("PULSERELAY_RETRY_BASE_SECONDS", 30))


def poll_seconds() -> int:
    """How often the background worker checks the queue."""
    return max(1, _int_env("PULSERELAY_POLL_SECONDS", 15))
