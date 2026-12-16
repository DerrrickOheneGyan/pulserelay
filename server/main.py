from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status

from server import config
from server import database as db
from server.adapters import ADAPTER_REGISTRY, PermanentPublishError
from server.models import (
    PlatformInfo,
    PostCreate,
    PostRecord,
    PostStatus,
    PostUpdate,
    Recurrence,
    StatsResponse,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
# httpx logs full request URLs at INFO, which would leak e.g. Telegram bot tokens.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("pulserelay.server")

# Serialises dispatch/cancel/edit so a post is never delivered twice concurrently.
_dispatch_lock = asyncio.Lock()


# --------------------------------------------------------------------------- #
# Delivery engine
# --------------------------------------------------------------------------- #
def _validate_for_platforms(content: str, platforms: List[str], tags: List[str]) -> None:
    problems = []
    for platform in platforms:
        adapter = ADAPTER_REGISTRY.get(platform)
        error = adapter.validate(content, tags) if adapter else f"unknown platform '{platform}'"
        if error:
            problems.append(f"{platform}: {error}")
    if problems:
        raise HTTPException(status_code=422, detail=problems)


def _spawn_next_occurrence(post: Dict[str, Any]) -> None:
    step = timedelta(days=1 if post["recurrence"] == Recurrence.DAILY.value else 7)
    next_at = db.parse_iso(post["scheduled_at"]) + step
    now = datetime.now(timezone.utc)
    while next_at <= now:
        next_at += step
    created = db.create_post(post["content"], post["platforms"], next_at, post["tags"], post["recurrence"])
    logger.info("Recurring post #%s -> queued #%s for %s", post["id"], created["id"], created["scheduled_at"])


async def dispatch_post(post_id: int, retry_failed: bool = False) -> Optional[Dict[str, Any]]:
    """Deliver a post to every platform that has not yet received it.

    Delivery state is tracked per platform, so a retry never re-posts to a
    platform that already succeeded.
    """
    async with _dispatch_lock:
        post = db.get_post(post_id)
        if post is None:
            return None
        allowed = {PostStatus.SCHEDULED.value} | ({PostStatus.FAILED.value} if retry_failed else set())
        if post["status"] not in allowed:
            return post

        deliveries: Dict[str, Dict[str, Any]] = post["deliveries"]
        if retry_failed and post["status"] == PostStatus.FAILED.value:
            for state in deliveries.values():
                if state.get("status") == "failed":
                    state.update(status="pending", attempts=0, final=False, error=None)

        max_retries = config.max_retries()
        for platform in post["platforms"]:
            state = deliveries.setdefault(platform, {"status": "pending", "attempts": 0})
            if state["status"] == "delivered" or state.get("final"):
                continue
            adapter = ADAPTER_REGISTRY.get(platform)
            state["attempts"] += 1
            if adapter is None:
                state.update(status="failed", final=True, error=f"Unknown platform: {platform}")
                continue
            try:
                receipt = await adapter.publish(
                    post["content"], post["tags"], idempotency_key=f"pulserelay-{post['id']}-{platform}"
                )
                state.update(status="delivered", final=True, error=None, receipt=receipt, delivered_at=db.utcnow_iso())
            except PermanentPublishError as exc:
                state.update(status="failed", final=True, error=str(exc)[:500])
            except Exception as exc:  # transient or unexpected: retry with backoff
                exhausted = state["attempts"] >= max_retries
                state.update(
                    status="failed" if exhausted else "retrying",
                    final=exhausted,
                    error=str(exc)[:500] or type(exc).__name__,
                )

        attempts = post["attempts"] + 1
        pending = [p for p in post["platforms"] if deliveries[p]["status"] in ("pending", "retrying")]
        failed = [p for p in post["platforms"] if deliveries[p]["status"] == "failed"]
        errors = [
            f"{p}: {deliveries[p]['error']}"
            for p in post["platforms"]
            if deliveries[p]["status"] != "delivered" and deliveries[p].get("error")
        ]
        last_error = "; ".join(errors) or None

        if not pending and not failed:
            updated = db.update_post(
                post_id, status=PostStatus.PUBLISHED.value, attempts=attempts, last_error=None,
                deliveries=deliveries, next_attempt_at=None, published_at=db.utcnow_iso(),
            )
            logger.info("Published post #%s to %s", post_id, post["platforms"])
            if post["recurrence"] != Recurrence.NONE.value:
                _spawn_next_occurrence(post)
        elif pending:
            worst = max(deliveries[p]["attempts"] for p in pending)
            delay = config.retry_base_seconds() * 2 ** (worst - 1)
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
            updated = db.update_post(
                post_id, status=PostStatus.SCHEDULED.value, attempts=attempts, last_error=last_error,
                deliveries=deliveries, next_attempt_at=db.to_iso(retry_at),
            )
            logger.warning("Post #%s attempt %s incomplete; retrying in %ss", post_id, attempts, delay)
        else:
            updated = db.update_post(
                post_id, status=PostStatus.FAILED.value, attempts=attempts, last_error=last_error,
                deliveries=deliveries, next_attempt_at=None,
            )
            logger.error("Post #%s failed: %s", post_id, last_error)
        return updated


async def process_due_queue() -> None:
    for post in db.get_due_posts(datetime.now(timezone.utc)):
        try:
            await dispatch_post(post["id"])
        except Exception:  # keep the worker alive whatever happens to one post
            logger.exception("Unexpected error dispatching post #%s", post["id"])


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    if config.api_key() == config.DEFAULT_API_KEY:
        logger.warning("PULSERELAY_API_KEY is the insecure default. Set a strong secret in .env before exposing this server.")
    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        process_due_queue, "interval", seconds=config.poll_seconds(),
        id="queue_worker", replace_existing=True, max_instances=1, coalesce=True,
    )
    scheduler.start()
    app.state.scheduler = scheduler
    logger.info("PulseRelay %s started; queue worker polling every %ss.", config.VERSION, config.poll_seconds())
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(
    title="PulseRelay Automation Server",
    version=config.VERSION,
    description="Self-hosted client-server social media scheduling and dispatch engine.",
    lifespan=lifespan,
)


def verify_api_key(x_api_key: Optional[str] = Header(None, alias="X-API-Key")) -> str:
    if not x_api_key or not secrets.compare_digest(x_api_key.encode(), config.api_key().encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing API key")
    return x_api_key


def _get_or_404(post_id: int) -> Dict[str, Any]:
    post = db.get_post(post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    return post


@app.get("/health")
async def health_check(request: Request):
    scheduler = getattr(request.app.state, "scheduler", None)
    return {
        "status": "ok",
        "version": config.VERSION,
        "worker_running": bool(scheduler and scheduler.running),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/v1/platforms", response_model=List[PlatformInfo])
async def list_platforms(_: str = Depends(verify_api_key)):
    return [
        PlatformInfo(
            name=a.name, configured=a.name == "mock" or a.is_configured(),
            max_length=a.max_length, required_env=list(a.required_env),
        )
        for a in ADAPTER_REGISTRY.values()
    ]


@app.get("/api/v1/stats", response_model=StatsResponse)
async def stats(_: str = Depends(verify_api_key)):
    return db.get_stats()


@app.post("/api/v1/posts", response_model=PostRecord, status_code=status.HTTP_201_CREATED)
async def schedule_post(payload: PostCreate, _: str = Depends(verify_api_key)):
    platforms = [p.value for p in payload.platforms]
    _validate_for_platforms(payload.content, platforms, payload.tags)
    return db.create_post(payload.content, platforms, payload.scheduled_at, payload.tags, payload.recurrence.value)


@app.get("/api/v1/posts", response_model=List[PostRecord])
async def get_posts(
    status_filter: Optional[PostStatus] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: str = Depends(verify_api_key),
):
    return db.list_posts(status_filter.value if status_filter else None, limit, offset)


@app.get("/api/v1/posts/{post_id}", response_model=PostRecord)
async def get_post(post_id: int, _: str = Depends(verify_api_key)):
    return _get_or_404(post_id)


@app.patch("/api/v1/posts/{post_id}", response_model=PostRecord)
async def edit_post(post_id: int, payload: PostUpdate, _: str = Depends(verify_api_key)):
    async with _dispatch_lock:
        post = _get_or_404(post_id)
        if post["status"] not in (PostStatus.SCHEDULED.value, PostStatus.FAILED.value):
            raise HTTPException(status_code=409, detail=f"Cannot edit a post that is {post['status']}")
        if any(d.get("status") == "delivered" for d in post["deliveries"].values()):
            raise HTTPException(status_code=409, detail="Cannot edit a post that was already delivered to some platforms")

        changes = payload.model_dump(exclude_unset=True)
        if "platforms" in changes:
            changes["platforms"] = [p.value if hasattr(p, "value") else p for p in changes["platforms"]]
        if "recurrence" in changes:
            changes["recurrence"] = changes["recurrence"].value
        for required in ("content", "platforms", "scheduled_at", "tags", "recurrence"):
            if required in changes and changes[required] is None:
                raise HTTPException(status_code=422, detail=f"{required} cannot be null")

        _validate_for_platforms(
            changes.get("content", post["content"]),
            changes.get("platforms", post["platforms"]),
            changes.get("tags", post["tags"]),
        )
        # An edit starts delivery afresh; editing a failed post re-queues it.
        changes.update(
            deliveries={}, attempts=0, last_error=None, next_attempt_at=None, status=PostStatus.SCHEDULED.value
        )
        return db.update_post(post_id, **changes)


@app.post("/api/v1/posts/{post_id}/trigger", response_model=PostRecord)
async def trigger_now(post_id: int, _: str = Depends(verify_api_key)):
    post = _get_or_404(post_id)
    if post["status"] not in (PostStatus.SCHEDULED.value, PostStatus.FAILED.value):
        raise HTTPException(status_code=409, detail=f"Post is already {post['status']}")
    return await dispatch_post(post_id, retry_failed=True)


@app.delete("/api/v1/posts/{post_id}", response_model=PostRecord)
async def cancel_post(post_id: int, _: str = Depends(verify_api_key)):
    async with _dispatch_lock:
        post = _get_or_404(post_id)
        if post["status"] not in (PostStatus.SCHEDULED.value, PostStatus.FAILED.value):
            raise HTTPException(status_code=409, detail=f"Cannot cancel a post that is {post['status']}")
        return db.update_post(post_id, status=PostStatus.CANCELLED.value, next_attempt_at=None)
