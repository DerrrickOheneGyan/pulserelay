# Changelog

## 0.2.0
### Added
- Adapters: **Mastodon**, **Bluesky**, **Telegram**; **LinkedIn** now actually posts (UGC Posts API).
- Per-platform delivery tracking (`deliveries`) with exponential backoff and a retry budget per platform.
- Permanent vs. transient error classification: 4xx rejections fail immediately; 429/5xx/network errors retry.
- Recurring posts (`daily` / `weekly`).
- API: `GET /posts/{id}`, `PATCH /posts/{id}`, `GET /platforms`, `GET /stats`, pagination on `GET /posts`.
- Per-platform length validation at schedule time (rejects over-limit posts with a 422).
- Python client library (`client/api.py`) and new CLI commands: `show`, `edit`, `platforms`, `stats`, `import` (CSV), `--at`, `--repeat`.
- Dockerfile, docker-compose, GitHub Actions CI, expanded test suite.
- Automatic migration of v0.1.0 databases.

### Fixed
- A retry no longer re-posts to platforms that already succeeded (duplicate posts).
- Published/cancelled posts can no longer be re-triggered; cancelling a published post is rejected.
- Posts are dispatched under a lock so the worker and manual triggers can't deliver the same post twice.
- Discord posts can no longer trigger `@everyone`/role mentions.
- API key comparison is constant-time; missing key returns 401.
- `httpx` request logging is suppressed so secrets in URLs (e.g. Telegram bot tokens) aren't logged.
- Naive timestamps are treated as UTC; stored timestamps use a fixed, sortable format.
- Tests previously used `:memory:` SQLite, which gives every connection its own empty database.

## 0.1.0
- Initial release.
