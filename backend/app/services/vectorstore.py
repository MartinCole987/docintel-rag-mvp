"""Vector store abstraction.

* SQLite  : embeddings live in a BLOB column; similarity is an exact cosine search in numpy
            (vectors are L2-normalised so cosine == dot product). Fast for tens of thousands
            of chunks per user - plenty for an MVP.
* Postgres: pgvector's `<=>` cosine-distance operator via SQLAlchemy.

EVERY query is filtered by `user_id` - this is the multi-tenant isolation boundary.
"""
from __future__ import annotations

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.orm import Session, joinedload

from ..config import get_settings
from ..models import Chunk, Document

settings = get_settings()


def search_similar(
    db: Session,
    *,
    user_id: int,
    query_vec: np.ndarray,
    model_id: str,
    top_k: int,
    document_ids: list[int] | None = None,
) -> list[tuple[Chunk, float]]:
    base_filters = [
        Chunk.user_id == user_id,
        Chunk.embedding_model == model_id,
        Chunk.embedding.is_not(None),
    ]
    if document_ids:
        base_filters.append(Chunk.document_id.in_(document_ids))

    if settings.is_postgres:
        # pgvector cosine distance (`<=>`); the query vector is passed as text and cast.
        qtxt = "[" + ",".join(f"{x:.7f}" for x in query_vec.tolist()) + "]"
        sql = (
            "SELECT id, 1 - (embedding <=> CAST(:q AS vector)) AS score FROM chunks "
            "WHERE user_id = :uid AND embedding_model = :model AND embedding IS NOT NULL "
            + ("AND document_id = ANY(:docs) " if document_ids else "")
            + "ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
        )
        params: dict = {"q": qtxt, "uid": user_id, "model": model_id, "k": top_k}
        if document_ids:
            params["docs"] = list(document_ids)
        rows = db.execute(text(sql), params).all()
        if not rows:
            return []
        by_id = {
            c.id: c
            for c in db.execute(
                select(Chunk).options(joinedload(Chunk.document)).where(Chunk.id.in_([r[0] for r in rows]))
            ).scalars()
        }
        return [(by_id[r[0]], float(r[1])) for r in rows]

    rows = db.execute(select(Chunk.id, Chunk.embedding).where(*base_filters)).all()
    if not rows:
        return []
    ids = [r[0] for r in rows]
    matrix = np.stack([r[1] for r in rows])  # (n, dim)
    scores = matrix @ query_vec.astype(np.float32)
    k = min(top_k, len(ids))
    top = np.argpartition(-scores, k - 1)[:k]
    top = top[np.argsort(-scores[top])]
    chunks = {
        c.id: c
        for c in db.execute(
            select(Chunk).options(joinedload(Chunk.document)).where(Chunk.id.in_([ids[i] for i in top]))
        ).scalars()
    }
    return [(chunks[ids[i]], float(scores[i])) for i in top]


def first_chunks(
    db: Session, *, user_id: int, document_ids: list[int] | None, limit: int
) -> list[Chunk]:
    """Opening chunk(s) of each (ready) document - used for 'summarise' style questions."""
    q = (
        select(Chunk)
        .join(Document, Document.id == Chunk.document_id)
        .options(joinedload(Chunk.document))
        .where(Chunk.user_id == user_id, Document.status == "ready", Chunk.chunk_index <= 2)
        .order_by(Chunk.document_id, Chunk.chunk_index)
    )
    if document_ids:
        q = q.where(Chunk.document_id.in_(document_ids))
    return list(db.execute(q.limit(limit)).scalars())
