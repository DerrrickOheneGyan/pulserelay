# PulseRelay

**PulseRelay** is an open-source, self-hosted **client–server social media automation engine**. The server owns scheduling, the persistent queue, per-platform delivery tracking and retries. Lightweight clients (a CLI and a Python library) control it remotely over a REST API.

## Features

- **7 platform adapters**: X, LinkedIn, Discord, Mastodon, Bluesky, Telegram, plus a `mock` adapter for safe testing
- **Persistent queue** (SQLite) with a background worker; posts survive restarts
- **Reliable delivery**: per-platform state, exponential backoff, and no duplicate posts when only some platforms fail
- **Smart error handling**: network errors / 429 / 5xx are retried; 4xx rejections and bad config fail fast
- **Recurring posts** (daily / weekly), **edit & reschedule**, **manual trigger / retry**, **cancel**
- **Validation up front**: per-platform length limits are checked when you schedule, not when it's too late
- **CLI + Python client library**, CSV bulk import
- API-key auth, Docker image, CI, test suite

## Architecture

```text
+-------------------+      REST / JSON (X-API-Key)      +----------------------------+
|  PulseRelay       |  ------------------------------>  |  PulseRelay Server         |
|  Client (CLI/API) |  <------------------------------  |  FastAPI + APScheduler     |
+-------------------+      Queue status & receipts     |  SQLite + Platform Adapters|
                                                        +----------------------------+
                                                                      |
                              +----------+---------+--------+--------+--------+----------+
                              v          v         v        v        v        v          v
                          [Discord]     [X]   [LinkedIn] [Mastodon] [Bluesky] [Telegram] [mock]
```

## Quickstart

Requires **Python 3.10+**.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then set PULSERELAY_API_KEY to a strong secret
```

Start the server:

```bash
uvicorn server.main:app --port 8000
```

Use the client (in another terminal):

```bash
python -m client.cli health
python -m client.cli platforms                       # which platforms are configured
python -m client.cli schedule "Hello from PulseRelay!" -p mock -m 2 -t oss,python
python -m client.cli schedule "Launch day" -p mastodon,bluesky --at 2026-12-25T09:00   # UTC
python -m client.cli schedule "Weekly tip" -p discord -r weekly
python -m client.cli list --status scheduled
python -m client.cli show 1                          # per-platform delivery details
python -m client.cli edit 1 --content "Better copy" --in-minutes 10
python -m client.cli trigger 1                       # publish now (also retries a failed post)
python -m client.cli cancel 1
python -m client.cli stats
python -m client.cli import posts.csv                # columns: content,platforms,scheduled_at,tags,recurrence
```

Interactive API docs are served at `http://127.0.0.1:8000/docs`.

### Python client

```python
from client.api import PulseRelayClient

with PulseRelayClient("http://127.0.0.1:8000", api_key="...") as pr:
    post = pr.schedule("Hello!", ["mastodon"], "2026-12-25T09:00:00Z", tags=["hello"])
    print(pr.get_post(post["id"])["status"])
```

### Docker

```bash
cp .env.example .env     # set PULSERELAY_API_KEY and any platform credentials
docker compose up -d
```

The database lives in a named volume. Run **a single worker** (the default): each worker process would run its own scheduler.

## Platforms & credentials

Set only the platforms you use in `.env`. `python -m client.cli platforms` shows what the server sees.

| Platform | Env vars | Limit | Notes |
|---|---|---|---|
| `mock` | none | – | `[fail]` in the text simulates a transient error, `[reject]` a permanent one |
| `discord` | `DISCORD_WEBHOOK_URL` | 2000 | Mentions are disabled so posts can't ping `@everyone` |
| `x` | `X_BEARER_TOKEN` | 280 | Must be an OAuth 2.0 **user-context** token with `tweet.write` (app-only tokens can't post) |
| `linkedin` | `LINKEDIN_ACCESS_TOKEN`, `LINKEDIN_AUTHOR_URN` | 3000 | Token needs `w_member_social`; URN like `urn:li:person:…` |
| `mastodon` | `MASTODON_BASE_URL`, `MASTODON_ACCESS_TOKEN` | 500 | Limit varies by instance; token needs `write:statuses` |
| `bluesky` | `BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD` | 300 | Use an **app password**, never your main password |
| `telegram` | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | 4096 | Bot must be allowed to post in the chat/channel |

> The X, LinkedIn, Mastodon, Bluesky and Telegram adapters are covered by mocked-HTTP tests only. Please test with your own accounts and open an issue if a platform's API has changed.

## How delivery works

1. A background worker checks the queue every `PULSERELAY_POLL_SECONDS` (default 15).
2. Each due post is delivered to every target platform that hasn't received it yet. Status is tracked per platform in `deliveries`.
3. Transient failures retry with backoff (`30s, 60s, 120s…`) up to `PULSERELAY_MAX_RETRIES` (default 3) per platform. Permanent failures stop immediately.
4. When every platform has delivered, the post is `published`. If any platform ends up failed, the post is `failed`; the platforms that succeeded are **not** re-posted. `trigger` on a failed post gives the failed platforms a fresh retry budget; `edit` re-queues it with fresh state.

## REST API

All `/api/v1` routes need the `X-API-Key` header.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness + worker status (no auth) |
| GET | `/api/v1/platforms` | Supported platforms and whether they're configured |
| GET | `/api/v1/stats` | Counts by status, next due time |
| POST | `/api/v1/posts` | Schedule a post |
| GET | `/api/v1/posts` | List (`status_filter`, `limit`, `offset`) |
| GET | `/api/v1/posts/{id}` | One post with delivery details |
| PATCH | `/api/v1/posts/{id}` | Edit / reschedule (scheduled or failed posts) |
| POST | `/api/v1/posts/{id}/trigger` | Publish now / retry failed |
| DELETE | `/api/v1/posts/{id}` | Cancel |

## Security notes

- Set a strong `PULSERELAY_API_KEY`; the server warns at startup if you kept the default.
- The API key and platform tokens travel in plain HTTP unless you terminate TLS. For anything beyond localhost, put the server behind a reverse proxy with HTTPS (Caddy, nginx, Traefik).
- Never commit `.env`. It's in `.gitignore`.

## Limitations

- Text posts only (no images/video yet).
- One server process; SQLite is plenty for personal/team use but not for a horizontally scaled deployment.
- X's URL-length counting and Bluesky's grapheme counting are approximated by character count.

## Running tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Contributing

PRs welcome, see [CONTRIBUTING.md](CONTRIBUTING.md). Adding a new platform is a ~20-line adapter in `server/adapters.py`.

## License

MIT
