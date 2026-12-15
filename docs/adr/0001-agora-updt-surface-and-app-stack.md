# ADR 0001: AGORA-updt port surface and removal of the `app/` stack

- Status: accepted
- Date: 2026-12-15
- Deciders: AGORA maintainers

## Context

The repository accumulated two Python stacks:

- The **live stack**: `main.py` (FastAPI, sync SQLAlchemy), `models.py`,
  `database.py` and `tests/`.
- The **`app/` stack**: an async SQLAlchemy + pydantic-settings layout with
  routers, services (RAG, Meta webhook) and settings. It was never wired
  into the running app: no `include_router` in `main.py`, no
  `app/__init__.py`, and imports such as `app.models`,
  `app.middleware.rate_limit`, `app.services.ocr` and
  `app.services.whatsapp_meta` do not exist in the tree. Nothing in `app/`
  could be imported as a package, let alone deployed.

A separate upstream (AGORA-updt) offered a broader product surface
(agent loop, dashboard, voice pipeline, Gemini fallback, RAG) built on
receipt-parsing helpers that are genuinely useful.

## Decision

1. **Port only the reusable OCR surface from AGORA-updt** into the live
   stack: the numeric/integer normalizers, OCR payload normalization,
   fallback item parsing, OCR output validation, the `_unit_price`
   line-total/quantity derivation, and their tests.
2. **Do not port** the AGORA-updt agent loop, dashboard, voice pipeline,
   Gemini fallback, or RAG layer. They are not needed by the current
   WhatsApp-gateway + AI-engine product, and porting them would import
   their dependencies and operational surface.
3. **Delete `app/`** (including `app/routers/whatsapp.py`,
   `app/services/rag.py`, `app/services/webhook_signature.py`,
   `app/settings.py`, `app/database.py`, `app/README.md`) and its
   standalone test `tests/test_webhook_signature.py`. The Meta Cloud API
   webhook path is removed: the live product uses the WhatsApp Web
   gateway (`index.js`) and does not expose a Meta webhook.

## Rationale

- Dead code that cannot even be imported is not a security control. The
  quarantined `app/` stack had a webhook handler that once acted on
  unsigned requests, and keeping it around invited someone to "fix" and
  deploy it by mistake.
- One model layer, one database session style, one entry point: less
  ambiguity for contributors and reviewers.
- The ported helpers are the parts with real value and full test
  coverage; everything else in AGORA-updt is recoverable if the product
  direction changes.

## How to restore

Everything deleted here is in git history:

```bash
git log --oneline -- app/                      # commits that touched the stack
git show <commit>:app/services/rag.py          # e.g. the RAG service
git checkout <commit> -- app/                  # restore the whole tree
```

The AGORA-updt agent loop, dashboard, voice pipeline, Gemini fallback and
RAG code live in the AGORA-updt repository, not here; re-importing them
means re-porting them against the live `main.py`/`models.py` stack and
re-adding their dependencies.
