# RapiKas vs RapiKas Agent — why two repos

This repo (`FlintsXzzz/rapikas`) and `FlintsXzzz/rapikas-agent` are **not forks of each
other anymore**. They are two different products sharing one origin (the old AGORA
codebase) and one rule: *features are proven in the lab, then graduate to production.*

## The split

| Dimension | **RapiKas** (this repo, production) | **RapiKas Agent** (lab) |
|---|---|---|
| Purpose | The shippable MVP: receipt photo → structured transaction → inventory | Experiment proving conversational-agent features (dashboard, voice, RAG) before they earn promotion |
| WhatsApp path | Node WhatsApp **Web gateway** (`index.js`, QR session, outbound only — no public webhook) | Meta **Cloud API webhook** (public URL, `hub.verify_token` handshake) |
| AI pipeline | Deterministic: gateway forwards media → Python AI engine (`main.py`) extracts/validates/stores | Conversational: LangGraph agent (`agent → tools → process_result`) with tool calling |
| Input modalities | Receipt photos (OCR) + one-line text (`/record-text` deterministic parser, graduated from lab patterns) | Text chat, **voice notes** (Gemini transcription), receipt photos |
| Ambiguity handling | Extraction/validation rules in the engine; invalid data is rejected; ambiguous text gets a format hint, never a guess | **Clarification-first**: agent asks back (`request_clarification`) instead of guessing amounts |
| Dashboard / UI | None — no user interface beyond WhatsApp itself | Per-tenant HTML dashboard + `/dashboard/summary`, `/dashboard/transactions` APIs |
| Memory / RAG | None | pgvector RAG per tenant (learns category habits), recent-SQL fallback |
| Tenancy | Single deployment, env-configured DB | Multi-tenant: every query scoped by `tenant_id`, users keyed by WhatsApp number |
| Data layer | Postgres via sync SQLAlchemy, Alembic at repo root (incl. idempotency migrations) | Postgres + `vector` extension (or Supabase), Alembic under `migrations/` |
| Security bar | Hardened: fail-closed engine auth, idempotency keys, rate limiting, loopback-only ports in compose, regression tests | Prototype posture — explicitly **not** deployed to real users |
| Runtime shape | Compose: gateway + ai-engine + postgres (3 services) | Single FastAPI app (`src/Engine.py`) + async tasks |
| Status rule | Only repo allowed to touch real user data | Features land here first; nothing graduates without tests in rapikas |

## Known overlap (intentional, frozen)

The OCR numeric normalizers, payload normalization, and `_unit_price` derivation exist in
both repos. The copy in **rapikas is canonical** (ported per ADR 0001, fully tested); the
copy in rapikas-agent is a frozen reference for the lab — fix bugs in rapikas, not in the lab.

## Graduation rule

A lab feature (dashboard, voice notes, agent loop, RAG) moves to rapikas only when:

1. It is ported against rapikas's stack (`main.py`/`index.js`), not copied wholesale —
   the lab's dependencies and operational surface do not come along.
2. It arrives with tests in rapikas's suite (the OCR helpers are the template).
3. It meets rapikas's security bar (auth, idempotency, rate limiting) before it can
   touch the production WhatsApp path.
4. The lab copy is then marked ported/removable — the lab stays a sketchpad, never a
   second production system.

## Which repo should I open?

- Deploying or fixing the live product → **rapikas** (this repo).
- Trying a conversational UX, voice input, dashboard, or category-learning → **rapikas-agent**.
- Unsure → rapikas. The lab exists to be wrong cheaply.
