# Contributing to PulseRelay

1. Fork and clone, then:
   ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -r requirements-dev.txt
   pytest
   ```
2. Create a branch, make your change, and add tests. CI must pass on Python 3.10–3.12.
3. Open a pull request describing what changed and why.

## Adding a platform adapter
1. Add the platform to `Platform` in `server/models.py`.
2. Subclass `SocialAdapter` in `server/adapters.py` (`name`, `max_length`, `required_env`, `publish`).
   Use `self._request(...)` so errors are classified correctly (transient vs. permanent).
3. Register it in `ADAPTER_REGISTRY`, document its env vars in `.env.example` and the README.
4. Add a test using `httpx.MockTransport` (see `tests/test_adapters.py`). Never call real APIs in tests.

## Security
Never commit tokens or `.env`. Report vulnerabilities privately rather than in a public issue.
