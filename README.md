# DocIntel - AI Document Intelligence SaaS (MVP)

Upload **PDF / DOCX / TXT** files and chat with them. Answers are grounded in *your* documents via
retrieval-augmented generation (RAG) and come with **source citations** (document, page/chunk, exact quote).

* **Backend:** Python FastAPI · SQLAlchemy 2 · JWT auth · interactive docs at `/docs`
* **Frontend:** dependency-free responsive SPA (vanilla JS, no Node/build step) served by FastAPI at `/`
* **Local-first:** SQLite (`data/app.db`) + built-in vector search. **Zero external services required.**
* **Cloud-ready:** flip one env var (`DATABASE_URL`) to use PostgreSQL + **pgvector** (Supabase); deploy API on Render, UI on Vercel.
* **No API key? No problem:** a local fallback ("demo mode") embeds with hashed n-gram vectors and answers
  extractively, so every feature works immediately. Add `OPENAI_API_KEY` or `GEMINI_API_KEY` for real LLM answers + semantic embeddings.

---

## Quick start (Windows PowerShell)

```powershell
# 1. create the virtualenv and install dependencies (Python 3.10+; developed on 3.14)
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt

# 2. (optional) configuration - the app runs without it
copy .env.example .env

# 3. run
.\.venv\Scripts\python run.py            # http://127.0.0.1:8000   (add --reload while developing)
```

macOS / Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python run.py`

Open:

| URL | What |
|---|---|
| http://127.0.0.1:8000 | Dashboard (register → upload → chat) |
| http://127.0.0.1:8000/docs | Interactive Swagger UI (click **Authorize**, log in with email/password) |
| http://127.0.0.1:8000/api/health | Health + which AI mode is active |

Try it with the generated samples in [`sample_docs/`](sample_docs) (`python scripts/make_samples.py` regenerates them):
*"What is the battery life of the Atlas-7?"*, *"How many vacation days do employees get?"*, *"What was Q3 revenue?"*

### Verify everything

```powershell
.\.venv\Scripts\python -m pytest backend/tests -q          # unit + API tests (isolated temp DB)
.\.venv\Scripts\python scripts\verify_e2e.py               # live check against the running server
```

---

## Configuration (`.env`)

See [`.env.example`](.env.example) for the full annotated list. The important ones:

| Variable | Default | Notes |
|---|---|---|
| `OPENAI_API_KEY` / `GEMINI_API_KEY` | empty | Empty ⇒ demo mode. Setting one switches chat **and** embeddings to that provider. |
| `LLM_PROVIDER` | `auto` | `auto` / `openai` / `gemini` / `mock` (force demo mode even if a key is set). |
| `DATABASE_URL` | empty ⇒ SQLite | `postgresql://…` enables PostgreSQL + pgvector. |
| `SECRET_KEY` | auto-generated | JWT signing key. Auto-created in `data/.secret_key`; **set it explicitly in production**. |
| `EMBEDDING_DIM` | `384` | Same size for every provider so the vector column never changes. |
| `MAX_UPLOAD_MB`, `CHUNK_SIZE`, `CHUNK_OVERLAP`, `TOP_K`, `MIN_SIMILARITY` | 15 / 900 / 150 / 5 / 0.08 | Ingestion & retrieval tuning. |
| `CORS_ORIGINS` | `*` | Comma-separated allowed origins when the UI is hosted elsewhere. |

> **Switching AI provider later:** vectors from different embedding models aren't comparable, so each chunk
> records the model that produced it. After adding a key, documents indexed in demo mode show a **Stale index**
> badge with a **Re-index** button (`POST /api/documents/{id}/reindex`); until re-indexed they are not searched.

---

## API overview

All endpoints except register/login/health require `Authorization: Bearer <token>`.

| Method & path | Purpose |
|---|---|
| `POST /api/auth/register` · `POST /api/auth/login` | Create account / log in → `{access_token, user}` |
| `GET /api/auth/me` | Current user |
| `POST /api/documents/upload` | multipart `file` (PDF/DOCX/TXT). Parsed + chunked immediately (corrupt files fail fast with a clear `422`), embedded in the background (`status`: `processing → ready/failed`) |
| `GET /api/documents` · `GET /api/documents/{id}` | List / inspect (with chunk text, page & section metadata) |
| `GET /api/documents/{id}/chunks/{chunk_id}` | One chunk (used by citation cards) |
| `POST /api/documents/{id}/reindex` · `DELETE /api/documents/{id}` | Re-embed / delete document + its vectors |
| `POST /api/chat` | `{message, conversation_id?, document_ids?, top_k?}` → answer + `citations[]` |
| `GET /api/conversations` · `GET/DELETE /api/conversations/{id}` | Thread history |
| `GET /api/usage` | Documents uploaded, chunks indexed, queries sent, estimated tokens |

A chat citation looks like:

```json
{ "index": 1, "document_id": 4, "document_name": "atlas7_datasheet.pdf", "chunk_id": 10,
  "chunk_number": 1, "page": 1, "section": null, "score": 0.3462,
  "snippet": "It has a maximum payload of 250 kilograms and a battery life of 14 hours on a single charge." }
```

`snippet` is always an exact substring of the stored chunk. Errors are returned as `{"detail": "<readable message>"}`:
`415` unsupported type · `422` empty/corrupt/password-protected/no-text file or invalid input · `409` duplicate file or email ·
`413` too large · `401` bad/missing token · `404` not found *or not yours*.

---

## Architecture

```
frontend/            SPA (index.html, app.js, styles.css, config.js)
backend/app/
  main.py            app, CORS, error handling, static frontend
  config.py          env-driven settings          database.py   engine/session (SQLite or Postgres)
  models.py          User, Document, Chunk, Conversation, Message, UsageEvent
  security.py        PBKDF2 password hashing + JWT   deps.py   current-user dependency
  routers/           auth · documents · chat · usage
  services/
    parsing.py       pypdf / python-docx / txt extraction with friendly errors
    chunking.py      sentence-aware overlapping chunks (+ page / section metadata)
    embeddings.py    local hash embedder | OpenAI | Gemini
    vectorstore.py   SQLite numpy cosine search | pgvector `<=>` search
    llm.py           OpenAI | Gemini | local extractive "mock LLM"
    rag.py           retrieve → generate → cite
backend/tests/       pytest suite (auth, parsing errors, RAG, citations, isolation, usage)
```

**Isolation.** Every table row carries `user_id` (chunks denormalise it on purpose) and every query - including the
vector search - filters on it. Cross-user access returns `404`, never `403`, so IDs aren't leaked. Tests assert user B
cannot read, delete, chat against, or retrieve user A's documents, chunks or conversations.

**Usage tracking.** An append-only `usage_events` ledger means lifetime counters (uploads, queries, tokens) survive
deleting documents; "chunks indexed" reflects what is currently searchable. Tokens are provider-reported when available,
otherwise estimated (~4 chars/token).

**pgvector readiness.** `Chunk.embedding` is a custom column type: a float32 BLOB on SQLite, `vector(EMBEDDING_DIM)` on
PostgreSQL. Only `services/vectorstore.py` differs between back-ends. Tables are created with `create_all` on startup (and
`CREATE EXTENSION vector` on Postgres) - adopt **Alembic** before you start evolving the schema in production.

---

## Deploy: Supabase (pgvector) + Render (API) + Vercel (UI)

> The PostgreSQL/pgvector code path is written but could **not** be exercised on the development machine (no Postgres
> available). Smoke-test it on a staging database first.

### 1. Supabase - database

1. Create a project at supabase.com. In **SQL Editor** run `create extension if not exists vector;` ([`scripts/supabase_setup.sql`](scripts/supabase_setup.sql)).
2. **Project Settings → Database → Connection string**: copy the **Session pooler** URI (port 5432; it is IPv4-friendly, which Render's free tier needs).
   Keep the form `postgresql://postgres.<ref>:<PASSWORD>@aws-0-<region>.pooler.supabase.com:5432/postgres`.

### 2. Render - FastAPI backend

1. Push this repo to GitHub, then **New → Blueprint** in Render (it reads [`render.yaml`](render.yaml)) - or create a *Web Service* manually:
   * Build: `pip install -r requirements-postgres.txt`
   * Start: `uvicorn backend.app.main:app --host 0.0.0.0 --port $PORT`
   * Health check path: `/api/health`
2. Environment variables: `DATABASE_URL` (from Supabase), `SECRET_KEY` (random, fixed), `OPENAI_API_KEY` or `GEMINI_API_KEY`,
   `SERVE_FRONTEND=false`, and `CORS_ORIGINS=https://<your-app>.vercel.app` (add after step 3).
3. Deploy and open `https://<service>.onrender.com/docs`. The app stores nothing on disk, so Render's ephemeral filesystem is fine.
   (Free instances sleep after inactivity - the first request can take ~30-60 s.)

### 3. Vercel - dashboard

1. **Add New Project** → import the repo → set **Root Directory** to `frontend`. No framework preset.
2. Add environment variable `API_BASE=https://<service>.onrender.com` (no trailing slash).
   [`frontend/vercel.json`](frontend/vercel.json) writes it into `config.js` at build time.
3. Deploy, then put the Vercel URL into Render's `CORS_ORIGINS`.

*Single-service alternative:* deploy only the Render service with `SERVE_FRONTEND=true` - the API and dashboard share one origin and you can skip Vercel/CORS.

### Production checklist

* Fixed `SECRET_KEY`, `CORS_ORIGINS` restricted to your UI origin.
* Add an HNSW index once you have many chunks (see the comment in `scripts/supabase_setup.sql`).
* Put rate limiting (e.g. a reverse proxy) in front of `/api/auth/*` and `/api/chat`.
* Background embedding uses FastAPI `BackgroundTasks` (in-process). For large volumes, move it to a worker queue (Celery/RQ/Arq).
* Scanned/image-only PDFs have no text layer; OCR is not included.

---

## Known limitations of the MVP

* **Demo mode is lexical, not semantic.** Hashed n-gram embeddings match on shared words (with light stemming), and the
  mock LLM quotes the most relevant sentences instead of paraphrasing. Add an API key for true semantic search and fluent answers.
* SQLite search is an exact in-memory cosine scan per user - fine for tens of thousands of chunks, not millions (use Postgres/pgvector).
* DOCX has no page numbers (Word paginates at render time), so citations use the nearest **section heading** plus chunk number.
* Original files are not stored - only extracted text, chunks and vectors.
* Token counts are estimates when the provider does not report usage (always the case in demo mode).
