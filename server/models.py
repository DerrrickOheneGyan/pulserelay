from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class Platform(str, Enum):
    X = "x"
    LINKEDIN = "linkedin"
    DISCORD = "discord"
    MASTODON = "mastodon"
    BLUESKY = "bluesky"
    TELEGRAM = "telegram"
    MOCK = "mock"


class PostStatus(str, Enum):
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Recurrence(str, Enum):
    NONE = "none"
    DAILY = "daily"
    WEEKLY = "weekly"


def _to_utc(value: datetime) -> datetime:
    """Naive datetimes are interpreted as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _clean_tags(tags: List[str]) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for raw in tags:
        tag = re.sub(r"[^\w]", "", raw.strip().lstrip("#"))
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            cleaned.append(tag)
    return cleaned


def _dedupe(items: list) -> list:
    return list(dict.fromkeys(items))


class PostCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000, description="Post body text")
    platforms: List[Platform] = Field(..., min_length=1, description="Target platforms")
    scheduled_at: datetime = Field(..., description="ISO-8601 timestamp (naive = UTC)")
    tags: List[str] = Field(default_factory=list)
    recurrence: Recurrence = Recurrence.NONE

    @field_validator("content")
    @classmethod
    def _content_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("content must not be blank")
        return v

    @field_validator("platforms")
    @classmethod
    def _unique_platforms(cls, v: List[Platform]) -> List[Platform]:
        return _dedupe(v)

    @field_validator("scheduled_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return _to_utc(v)

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: List[str]) -> List[str]:
        return _clean_tags(v)


class PostUpdate(BaseModel):
    """Partial update for a post that has not been published yet."""

    content: Optional[str] = Field(None, min_length=1, max_length=2000)
    platforms: Optional[List[Platform]] = Field(None, min_length=1)
    scheduled_at: Optional[datetime] = None
    tags: Optional[List[str]] = None
    recurrence: Optional[Recurrence] = None

    @field_validator("content")
    @classmethod
    def _content_not_blank(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("content must not be blank")
        return v

    @field_validator("platforms")
    @classmethod
    def _unique_platforms(cls, v):
        return _dedupe(v) if v is not None else v

    @field_validator("scheduled_at")
    @classmethod
    def _utc(cls, v):
        return _to_utc(v) if v is not None else v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v):
        return _clean_tags(v) if v is not None else v

    @model_validator(mode="after")
    def _at_least_one(self):
        if not self.model_fields_set:
            raise ValueError("provide at least one field to update")
        return self


class PostRecord(BaseModel):
    id: int
    content: str
    platforms: List[str]
    scheduled_at: str
    status: PostStatus
    tags: List[str]
    attempts: int
    last_error: Optional[str] = None
    created_at: str
    deliveries: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    next_attempt_at: Optional[str] = None
    recurrence: Recurrence = Recurrence.NONE
    published_at: Optional[str] = None


class PlatformInfo(BaseModel):
    name: str
    configured: bool
    max_length: Optional[int] = None
    required_env: List[str] = Field(default_factory=list)


class StatsResponse(BaseModel):
    total: int
    counts: Dict[str, int]
    next_scheduled_at: Optional[str] = None
