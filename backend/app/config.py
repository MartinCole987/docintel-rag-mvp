"""Application settings, loaded from environment variables / the project-root `.env` file."""
from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "AI Document Intelligence"
    environment: str = "development"

    # --- Storage -----------------------------------------------------------------
    data_dir: Path = ROOT_DIR / "data"
    # Empty -> SQLite at <data_dir>/app.db. Set to a PostgreSQL URL for production
    # (pgvector is then used automatically for vector search).
    database_url: str = ""

    # --- Auth --------------------------------------------------------------------
    # Empty -> a random key is generated once and persisted in <data_dir>/.secret_key
    secret_key: str = ""
    access_token_expire_minutes: int = 60 * 24 * 7
    password_min_length: int = 8

    # --- AI providers ------------------------------------------------------------
    openai_api_key: str = ""
    gemini_api_key: str = ""
    # auto | openai | gemini | mock   ("auto" picks whichever key is configured, else mock)
    llm_provider: str = "auto"
    openai_chat_model: str = "gpt-4o-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    openai_base_url: str = "https://api.openai.com/v1"
    gemini_chat_model: str = "gemini-2.5-flash"
    gemini_embedding_model: str = "gemini-embedding-001"
    # All providers are asked for vectors of this size so the DB column stays fixed.
    embedding_dim: int = 384

    # --- Ingestion / RAG ---------------------------------------------------------
    max_upload_mb: int = 15
    chunk_size: int = 900  # characters
    chunk_overlap: int = 150  # characters
    top_k: int = 5
    min_similarity: float = 0.08  # chunks scoring below this are treated as irrelevant

    # --- HTTP --------------------------------------------------------------------
    cors_origins: str = "*"  # comma separated list
    serve_frontend: bool = True

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def effective_database_url(self) -> str:
        url = self.database_url.strip()
        if not url:
            return f"sqlite:///{self.sqlite_path.as_posix()}"
        # Normalise common provider URL styles to the psycopg3 driver.
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url

    @property
    def is_postgres(self) -> bool:
        return self.effective_database_url.startswith("postgresql")

    @property
    def jwt_secret(self) -> str:
        if self.secret_key:
            return self.secret_key
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / ".secret_key"
        if path.exists():
            return path.read_text().strip()
        key = secrets.token_urlsafe(48)
        path.write_text(key)
        return key

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def resolved_llm_provider(self) -> str:
        p = self.llm_provider.lower().strip()
        if p == "openai" and self.openai_api_key:
            return "openai"
        if p == "gemini" and self.gemini_api_key:
            return "gemini"
        if p == "auto":
            if self.openai_api_key:
                return "openai"
            if self.gemini_api_key:
                return "gemini"
        return "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
