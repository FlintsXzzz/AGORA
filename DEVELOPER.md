# Developer Notes — AGORA

## Overview

- Entry points:
  - Node WhatsApp gateway: `index.js`
  - Python AI Engine (FastAPI): `main.py`

## Run with Docker (recommended)

- Requires Docker and Docker Compose
- From repo root:

  ```bash
  docker compose up --build
  ```

## Run locally (without Docker)

### Python AI Engine

```bash
python -m pip install -r agora_requirements.txt
alembic upgrade head
python -m uvicorn main:app --reload --port 8000
```

Required env: `NVIDIA_API_KEY`, `DATABASE_URL`, `AGORA_STORAGE_DIR` (optional)

### Node WhatsApp Gateway

Ensure Node 18+ and native dependencies for puppeteer are available.

```bash
node index.js
```

Env: `AI_ENGINE_BASE_URL` (default `http://ai-engine:8000`), `WWEBJS_SESSION_DIR` (optional)

## AI Engine API

| Method | Endpoint | Auth | Notes |
|--------|----------|------|-------|
| GET | `/` | none | Health/root check |
| GET | `/users/by-whatsapp/{number}` | `X-AI-Engine-Token` | Resolves a WhatsApp number to a user |
| POST | `/transactions` | `X-AI-Engine-Token` | Optional `Idempotency-Key` header |
| POST | `/extract-receipt` | `X-AI-Engine-Token` | Rate limited per client host |

Auth: when `AI_ENGINE_TOKEN` is set, every endpoint except `GET /`
requires the `X-AI-Engine-Token` header (constant-time comparison,
401 otherwise). The Node gateway (`index.js`) sends the header when the
same env var is present.

When `AI_ENGINE_TOKEN` is **unset** the engine now fails closed: the
protected endpoints return `503 {"detail": "engine token not configured"}`
instead of running open. For local development only, set
`AI_ENGINE_ALLOW_INSECURE=1` to restore the old open behaviour (an
ERROR is logged at startup). Interactive docs (`/docs`, `/redoc`,
`/openapi.json`) are served only in that unauthenticated dev mode; they
are disabled whenever a token is configured.

`POST /transactions` accepts an optional `Idempotency-Key` header. A
replay with the same key and the same payload for the same tenant
returns the original transaction (200) instead of inserting a duplicate.
Reusing a key with a **different** payload returns `409 Conflict`
(the stored `idempotency_hash` is the sha256 of the canonical request
JSON); the same key for a different tenant is independent. The
uniqueness is enforced by
`UniqueConstraint(tenant_id, idempotency_key)` (Alembic migrations
`20261215_0002` and `20261215_0003`).

## Environment variables

| Variable | Used by | Default | Notes |
|----------|---------|---------|-------|
| `AI_ENGINE_TOKEN` | `main.py`, `index.js` | unset | Shared secret; unset = fail closed (503) unless insecure mode is allowed |
| `AI_ENGINE_ALLOW_INSECURE` | `main.py` | `0` | `1` = allow the API without a token (local dev only; ERROR is logged) |
| `POSTGRES_PASSWORD` | `compose.yaml`, `database.py` | **required** unless `DATABASE_URL` is set | Compose fails loudly if unset |
| `POSTGRES_USER` | `database.py` | `postgres` | DSN user (percent-encoded) |
| `POSTGRES_HOST` | `database.py` | `localhost` | DSN host |
| `POSTGRES_PORT` | `database.py` | `5432` | DSN port |
| `POSTGRES_DB` | `database.py` | `agora` | DSN database name |
| `OCR_RATE_LIMIT_PER_MINUTE` | `main.py` | `60` | Per-host fixed window on `/extract-receipt`; `0` disables |
| `LOOKUP_RATE_LIMIT_PER_MINUTE` | `main.py` | `60` | Per-host fixed window on `/users/by-whatsapp`; `0` disables |
| `OCR_MAX_CONCURRENCY` | `main.py` | `4` | Max concurrent upstream OCR calls; excess requests get a fast `503 OCR busy` |
| `AI_ENGINE_TRUST_PROXY` | `main.py` | `0` | `1` = rate-limit key from first `X-Forwarded-For` entry (only behind a proxy you control) |
| `NVIDIA_API_KEY` | `main.py` | **required** | Startup aborts if missing |
| `NVIDIA_API_URL` | `main.py` | hardcoded | NVIDIA NIM chat completions endpoint (currently a constant in `main.py`) |
| `DATABASE_URL` | `database.py` | built from `POSTGRES_*` | Full SQLAlchemy DSN; when set it is used verbatim and overrides the parts |
| `AGORA_STORAGE_DIR` | compose | `/app/storage` | Local artifact storage |
| `AI_ENGINE_BASE_URL` | `index.js` | `http://ai-engine:8000` | Gateway → engine URL |

## Trust model

The AI Engine is fail-closed: without `AI_ENGINE_TOKEN` the protected
endpoints answer `503` unless `AI_ENGINE_ALLOW_INSECURE=1` is set
explicitly (local dev; the API is then unauthenticated and must only be
reachable on a trusted network or loopback interface, and an ERROR is
logged at startup). Set the token for anything shared.
The gateway → engine hop carrying that token must run over TLS or a
private-only network; in `compose.yaml` the Docker network is the
boundary (the token is not encrypted in transit inside it).

In `compose.yaml` the engine API and the debug inspector are published on
loopback only (`127.0.0.1`). `AI_ENGINE_TOKEN` for the engine comes from
`./.env` via `env_file`; do not re-declare it under `environment:` (that
overrides `env_file` and an empty value would silently disable auth).
The gateway and debug services interpolate it from the same `.env`.

`POST /extract-receipt` and `GET /users/by-whatsapp/{number}` are rate
limited per client host, but the in-process limiter is per worker
process and its state is capped (expired windows are pruned, oldest
first beyond the cap). `X-Forwarded-For` is only honoured when
`AI_ENGINE_TRUST_PROXY=1`; otherwise the socket peer is used. When the
flag **is** enabled, the leftmost XFF entry is trusted verbatim and is
therefore spoofable by any client that can reach the engine directly:
only enable it behind a reverse proxy that overwrites the header.

`/extract-receipt` also caps concurrent upstream OCR calls
(`OCR_MAX_CONCURRENCY`); extra requests are rejected immediately with
`503 OCR busy` rather than queuing.

### Phone-number lookup

`/users/by-whatsapp/{number}` tries the number as given plus the
`62`/`0`/bare-national variants and the canonical form
(`normalize_phone`: digits only, `0…` → `62…`). If the variants match more
than one distinct user the endpoint returns `409 ambiguous phone number`
instead of silently picking the first row. Stored numbers are **not yet
canonicalized**; a data migration to normalize `users.whatsapp_number` is
deferred (follow-up).

## Accepted-but-ignored request fields

`SaveTransactionRequest` accepts `source`, `transaction_date`,
`payment_method`, and `currency` for forward compatibility, but the
current schema has no columns for them, so they are not persisted
(`source` defaults to `whatsapp`, `currency` to `IDR`). Only
`idempotency_key` was added to the schema in this pass.

## Tests

- Python: install dev deps and run pytest

  ```bash
  python -m pip install -r requirements-dev.txt
  pytest
  ```

- Gateway helpers: `node --test tests/*.test.js`

## Dependency lock

`requirements.lock` is the hashed lock of `agora_requirements.txt`
(generated with `uv pip compile --generate-hashes --python-version 3.11`).
`Dockerfile.ai-engine` installs from it with `pip --require-hashes`; the
CI test job still installs `requirements-dev.txt` for tooling. Regenerate
after changing `agora_requirements.txt`.

## CI

- A basic GitHub Actions workflow is provided at `.github/workflows/ci.yml` to run Python tests and an npm audit step.

## Notes

- **Storage**: `AGORA_STORAGE_DIR` dapat dipakai untuk artefak file lokal (opsional), sementara data transaksi disimpan di database melalui SQLAlchemy.
- **Database migrations**: schema management is done with Alembic (`alembic upgrade head`) instead of `Base.metadata.create_all`.
- **NVIDIA integration**: set `NVIDIA_API_KEY` in environment or `.env` before starting AI Engine.
- This document is a minimal runbook; expand as needed (troubleshooting, test coverage, local mocking).
