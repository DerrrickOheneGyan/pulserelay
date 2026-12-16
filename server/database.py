from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from server import config

# Columns added after v0.1.0; applied automatically to older databases.
_MIGRATIONS = {
    "deliveries": "TEXT NOT NULL DEFAULT '{}'",
    "next_attempt_at": "TEXT",
    "recurrence": "TEXT NOT NULL DEFAULT 'none'",
    "published_at": "TEXT",
}
_JSON_FIELDS = {"platforms", "tags", "deliveries"}
_UPDATABLE = {
    "content", "platforms", "scheduled_at", "status", "tags", "attempts",
    "last_error", "deliveries", "next_attempt_at", "recurrence", "published_at",
}
_STATUSES = ("scheduled", "published", "failed", "cancelled")


def to_iso(dt: datetime) -> str:
    """Fixed-width UTC format so string comparison in SQL matches time order."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def utcnow_iso() -> str:
    return to_iso(datetime.now(timezone.utc))


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(config.db_path(), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                platforms TEXT NOT NULL,
                scheduled_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'scheduled',
                tags TEXT NOT NULL DEFAULT '[]',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TEXT NOT NULL,
                deliveries TEXT NOT NULL DEFAULT '{}',
                next_attempt_at TEXT,
                recurrence TEXT NOT NULL DEFAULT 'none',
                published_at TEXT
            )
            """
        )
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(posts)")}
        for column, ddl in _MIGRATIONS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE posts ADD COLUMN {column} {ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_status_time ON posts (status, scheduled_at)")


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "content": row["content"],
        "platforms": json.loads(row["platforms"]),
        "scheduled_at": row["scheduled_at"],
        "status": row["status"],
        "tags": json.loads(row["tags"]),
        "attempts": row["attempts"],
        "last_error": row["last_error"],
        "created_at": row["created_at"],
        "deliveries": json.loads(row["deliveries"] or "{}"),
        "next_attempt_at": row["next_attempt_at"],
        "recurrence": row["recurrence"],
        "published_at": row["published_at"],
    }


def create_post(
    content: str,
    platforms: List[str],
    scheduled_at: datetime,
    tags: List[str],
    recurrence: str = "none",
) -> Dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO posts (content, platforms, scheduled_at, status, tags, recurrence, created_at)
            VALUES (?, ?, ?, 'scheduled', ?, ?, ?)
            """,
            (content, json.dumps(platforms), to_iso(scheduled_at), json.dumps(tags), recurrence, utcnow_iso()),
        )
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_dict(row)


def get_post(post_id: int) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return _row_to_dict(row) if row else None


def list_posts(status: Optional[str] = None, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
    query = "SELECT * FROM posts"
    params: list = []
    if status:
        query += " WHERE status = ?"
        params.append(status)
    query += " ORDER BY scheduled_at ASC, id ASC"
    if limit is not None:
        query += " LIMIT ? OFFSET ?"
        params += [limit, offset]
    with get_conn() as conn:
        return [_row_to_dict(r) for r in conn.execute(query, params).fetchall()]


def get_due_posts(now_utc: datetime) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM posts
            WHERE status = 'scheduled' AND COALESCE(next_attempt_at, scheduled_at) <= ?
            ORDER BY scheduled_at ASC, id ASC
            """,
            (to_iso(now_utc),),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


def update_post(post_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
    """Update whitelisted columns. JSON fields and datetimes are encoded here."""
    unknown = set(fields) - _UPDATABLE
    if unknown:
        raise ValueError(f"Cannot update columns: {sorted(unknown)}")
    if not fields:
        return get_post(post_id)
    values = []
    for key, value in fields.items():
        if key in _JSON_FIELDS:
            value = json.dumps(value)
        elif isinstance(value, datetime):
            value = to_iso(value)
        values.append(value)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with get_conn() as conn:
        conn.execute(f"UPDATE posts SET {assignments} WHERE id = ?", (*values, post_id))
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        return _row_to_dict(row) if row else None


def get_stats() -> Dict[str, Any]:
    with get_conn() as conn:
        counts = {s: 0 for s in _STATUSES}
        for row in conn.execute("SELECT status, COUNT(*) AS n FROM posts GROUP BY status"):
            counts[row["status"]] = row["n"]
        nxt = conn.execute(
            "SELECT MIN(COALESCE(next_attempt_at, scheduled_at)) AS t FROM posts WHERE status = 'scheduled'"
        ).fetchone()
    return {"total": sum(counts.values()), "counts": counts, "next_scheduled_at": nxt["t"]}
