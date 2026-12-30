"""Pydantic request/response schemas."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_serializer("*", when_used="json", check_fields=False)
    def _dt(self, v: Any):
        # DB timestamps are naive UTC; tag them so browsers parse them correctly.
        if isinstance(v, datetime):
            return v.isoformat() + ("Z" if v.tzinfo is None else "")
        return v


# ---- auth ---------------------------------------------------------------------------
class RegisterRequest(BaseModel):
    email: str
    password: str = Field(min_length=1, max_length=128)
    full_name: str = Field(default="", max_length=120)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if not EMAIL_RE.match(v) or len(v) > 255:
            raise ValueError("Please enter a valid email address.")
        return v


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return v.strip().lower()


class UserOut(ORMModel):
    id: int
    email: str
    full_name: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# ---- documents ----------------------------------------------------------------------
class DocumentOut(ORMModel):
    id: int
    filename: str
    file_type: str
    size_bytes: int
    page_count: int | None
    chunk_count: int
    char_count: int
    status: str
    error: str | None
    needs_reindex: bool = False
    created_at: datetime


class ChunkOut(ORMModel):
    id: int
    document_id: int
    chunk_index: int
    page: int | None
    section: str | None
    text: str
    token_estimate: int


class DocumentDetail(DocumentOut):
    chunks: list[ChunkOut] = []
    chunks_total: int = 0


# ---- chat ---------------------------------------------------------------------------
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    document_ids: list[int] | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)

    @field_validator("message")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Message cannot be empty.")
        return v


class Citation(BaseModel):
    index: int  # the [n] marker used in the answer text
    document_id: int
    document_name: str
    chunk_id: int
    chunk_number: int
    page: int | None = None
    section: str | None = None
    snippet: str
    score: float


class MessageOut(ORMModel):
    id: int
    role: str
    content: str
    citations: list[Citation] | None = None
    provider: str | None = None
    tokens: int = 0
    created_at: datetime


class ChatResponse(BaseModel):
    conversation_id: int
    conversation_title: str
    user_message: MessageOut
    assistant_message: MessageOut
    provider: str


class ConversationOut(ORMModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ConversationDetail(ORMModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[MessageOut]


# ---- usage --------------------------------------------------------------------------
class UsageOut(BaseModel):
    documents_uploaded: int
    documents_active: int
    chunks_indexed: int
    queries_sent: int
    tokens_used: int
    llm_provider: str
    embedding_model: str
    mock_mode: bool
