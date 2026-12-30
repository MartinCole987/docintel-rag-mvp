"""FastAPI application entrypoint.  Run:  uvicorn backend.app.main:app  (from the project root)."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT_DIR, get_settings
from .database import init_db
from .routers import auth, chat, documents, usage
from .services.embeddings import get_embedder

settings = get_settings()
log = logging.getLogger("app")
FRONTEND_DIR = ROOT_DIR / "frontend"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    mode = settings.resolved_llm_provider
    log.warning(
        "AI mode: %s | embeddings: %s | database: %s",
        "MOCK (no API key configured - local fallback)" if mode == "mock" else mode.upper(),
        get_embedder().model_id,
        "PostgreSQL+pgvector" if settings.is_postgres else f"SQLite ({settings.sqlite_path})",
    )
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "Upload PDF / DOCX / TXT files, then chat with them. Answers are grounded in your own "
        "documents and come with source citations. Authenticate via `/api/auth/register` or "
        "`/api/auth/login`, then click **Authorize** and paste the token."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=settings.cors_origin_list != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError):
    """Turn pydantic errors into one readable `detail` string."""
    msgs = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"] if p not in ("body", "query", "path"))
        msg = str(err["msg"]).removeprefix("Value error, ")
        msgs.append(f"{loc}: {msg}" if loc else msg)
    return JSONResponse(status_code=422, content={"detail": "; ".join(msgs) or "Invalid request."})


app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(chat.router)
app.include_router(usage.router)


@app.get("/api/health", tags=["meta"])
def health():
    return {
        "status": "ok",
        "llm_provider": settings.resolved_llm_provider,
        "mock_mode": settings.resolved_llm_provider == "mock",
        "embedding_model": get_embedder().model_id,
        "database": "postgresql" if settings.is_postgres else "sqlite",
    }


if settings.serve_frontend and FRONTEND_DIR.exists():
    # Mounted last so every /api, /docs and /openapi.json route takes precedence.
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
