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
| `AI_ENGINE_TOKEN` | `main.py`, `index.js` | unset | Shared secret; unset = open API (dev) |
| `POSTGRES_PASSWORD` | `compose.yaml`, `database.py` | **required** unless `DATABASE_URL` is set | Compose fails loudly if unset |
| `POSTGRES_USER` | `database.py` | `postgres` | DSN user (percent-encoded) |
| `POSTGRES_HOST` | `database.py` | `localhost` | DSN host |
| `POSTGRES_PORT` | `database.py` | `5432` | DSN port |
| `POSTGRES_DB` | `database.py` | `agora` | DSN database name |
| `OCR_RATE_LIMIT_PER_MINUTE` | `main.py` | `60` | Per-host fixed window; `0` disables |
| `AI_ENGINE_TRUST_PROXY` | `main.py` | `0` | `1` = rate-limit key from first `X-Forwarded-For` entry (only behind a proxy you control) |
| `NVIDIA_API_KEY` | `main.py` | **required** | Startup aborts if missing |
| `NVIDIA_API_URL` | `main.py` | hardcoded | NVIDIA NIM chat completions endpoint (currently a constant in `main.py`) |
| `DATABASE_URL` | `database.py` | built from `POSTGRES_*` | Full SQLAlchemy DSN; when set it is used verbatim and overrides the parts |
| `AGORA_STORAGE_DIR` | compose | `/app/storage` | Local artifact storage |
| `AI_ENGINE_BASE_URL` | `index.js` | `http://ai-engine:8000` | Gateway → engine URL |

## Trust model

When `AI_ENGINE_TOKEN` is unset the AI Engine is **unauthenticated** and
must only be reachable on a trusted network or loopback interface
(a warning is logged at startup). Set the token for anything shared.
The gateway → engine hop carrying that token must run over TLS or a
private-only network; in `compose.yaml` the Docker network is the
boundary (the token is not encrypted in transit inside it).

`POST /extract-receipt` is additionally rate limited per client host, but
the in-process limiter is per worker process. `X-Forwarded-For` is only
honoured when `AI_ENGINE_TRUST_PROXY=1`; otherwise the socket peer is
used, so clients cannot dodge the limit by spoofing the header.

## Accepted-but-ignored request fields

`SaveTransactionRequest` accepts `source`, `transaction_date`,
`payment_method`, and `currency` for forward compatibility, but the
current schema has no columns for them, so they are not persisted
(`source` defaults to `whatsapp`, `currency` to `IDR`). Only
`idempotency_key` was added to the schema in this pass.

## Tests

- Python: install deps and run pytest

  ```bash
  python -m pip install -r agora_requirements.txt
  pytest
  ```

## CI

- A basic GitHub Actions workflow is provided at `.github/workflows/ci.yml` to run Python tests and an npm audit step.

## Notes

- **Storage**: `AGORA_STORAGE_DIR` dapat dipakai untuk artefak file lokal (opsional), sementara data transaksi disimpan di database melalui SQLAlchemy.
- **Database migrations**: schema management is done with Alembic (`alembic upgrade head`) instead of `Base.metadata.create_all`.
- **NVIDIA integration**: set `NVIDIA_API_KEY` in environment or `.env` before starting AI Engine.
- This document is a minimal runbook; expand as needed (troubleshooting, test coverage, local mocking).
