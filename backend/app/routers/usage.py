from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models import Chunk, Document, UsageEvent, User
from ..schemas import UsageOut
from ..services.embeddings import get_embedder
from ..config import get_settings

router = APIRouter(prefix="/api", tags=["usage"])
settings = get_settings()


@router.get("/usage", response_model=UsageOut)
def usage(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    def count_events(kind: str) -> int:
        return db.execute(
            select(func.count()).select_from(UsageEvent).where(UsageEvent.user_id == user.id, UsageEvent.kind == kind)
        ).scalar_one()

    tokens = db.execute(
        select(func.coalesce(func.sum(UsageEvent.tokens), 0)).where(UsageEvent.user_id == user.id)
    ).scalar_one()
    docs_active = db.execute(
        select(func.count()).select_from(Document).where(Document.user_id == user.id)
    ).scalar_one()
    chunks = db.execute(
        select(func.count()).select_from(Chunk).where(Chunk.user_id == user.id, Chunk.embedding.is_not(None))
    ).scalar_one()
    provider = settings.resolved_llm_provider
    return UsageOut(
        documents_uploaded=count_events("upload"),
        documents_active=docs_active,
        chunks_indexed=chunks,
        queries_sent=count_events("query"),
        tokens_used=int(tokens),
        llm_provider=provider,
        embedding_model=get_embedder().model_id,
        mock_mode=provider == "mock",
    )
