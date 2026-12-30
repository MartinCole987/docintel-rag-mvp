"""Retrieval-augmented generation pipeline: retrieve -> generate -> cite."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Document, Message
from .chunking import estimate_tokens
from .embeddings import EmbeddingError, get_embedder
from .llm import Context, generate_answer, is_greeting
from .snippets import best_snippet
from .vectorstore import first_chunks, search_similar

settings = get_settings()

_SUMMARY_RE = re.compile(
    r"\b(summari[sz]e|summary|overview|tl;?dr|gist|what (is|are) (this|these|the) (document|file|doc)s?\b.*(about)?|what('s| is) it about)\b",
    re.I,
)
_CITE_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


class RagError(Exception):
    pass


@dataclass
class RagResult:
    text: str
    citations: list[dict] = field(default_factory=list)
    tokens: int = 0
    provider: str = "none"
    note: str | None = None


def _retrieval_query(question: str, history: list[Message]) -> str:
    """Short follow-ups ('and the second one?') are enriched with the previous user turn."""
    if len(question.split()) < 5:
        prev = [m.content for m in history if m.role == "user"]
        if prev:
            return f"{prev[-1]} {question}"
    return question


def answer_question(
    db: Session,
    *,
    user_id: int,
    question: str,
    history: list[Message],
    document_ids: list[int] | None,
    top_k: int | None,
) -> RagResult:
    k = top_k or settings.top_k
    q_tokens = estimate_tokens(question)

    if is_greeting(question):
        return RagResult(
            "Hello! Ask me anything about your uploaded documents and I'll answer with source citations.",
            tokens=q_tokens,
            provider="none",
        )

    doc_q = select(Document).where(Document.user_id == user_id, Document.status == "ready")
    if document_ids:
        doc_q = doc_q.where(Document.id.in_(document_ids))
    docs = list(db.execute(doc_q).scalars())
    if not docs:
        if document_ids:
            raise RagError("None of the selected documents are available or ready yet.")
        return RagResult(
            "You haven't uploaded any processed documents yet. Upload a PDF, DOCX or TXT file "
            "from the Documents panel and then ask me questions about it.",
            tokens=q_tokens,
        )
    scope_ids = [d.id for d in docs]

    embedder = get_embedder()
    retrieved: list[tuple[object, float]] = []
    if _SUMMARY_RE.search(question):
        retrieved = [(c, 1.0) for c in first_chunks(db, user_id=user_id, document_ids=scope_ids, limit=k)]
    if not retrieved:
        try:
            qvec = embedder.embed_query(_retrieval_query(question, history))
        except EmbeddingError as exc:
            raise RagError(f"The embedding provider failed: {exc}") from exc
        hits = search_similar(
            db,
            user_id=user_id,
            query_vec=qvec,
            model_id=embedder.model_id,
            top_k=k,
            document_ids=scope_ids,
        )
        retrieved = [(c, s) for c, s in hits if s >= settings.min_similarity]

    if not retrieved:
        stale = any(d.embedding_model != embedder.model_id for d in docs)
        msg = "I couldn't find anything relevant to that question in your documents."
        if stale:
            msg += (
                " Note: some documents were indexed with a different embedding model - "
                "use 'Re-index' in the Documents panel so they can be searched."
            )
        return RagResult(msg, tokens=q_tokens, provider="none")

    contexts = [
        Context(
            index=i,
            document_name=c.document.filename,
            page=c.page,
            section=c.section,
            text=c.text,
            score=s,
        )
        for i, (c, s) in enumerate(retrieved, start=1)
    ]
    hist = [{"role": m.role, "content": m.content} for m in history]
    result = generate_answer(question, contexts, hist)

    cited: list[int] = []
    for m in _CITE_RE.finditer(result.text):
        for n in re.split(r"\s*,\s*", m.group(1)):
            idx = int(n)
            if 1 <= idx <= len(contexts) and idx not in cited:
                cited.append(idx)
    if not cited:
        cited = [c.index for c in contexts[: min(3, len(contexts))]]

    citations = []
    for idx in cited:
        chunk, score = retrieved[idx - 1]
        citations.append(
            {
                "index": idx,
                "document_id": chunk.document_id,
                "document_name": chunk.document.filename,
                "chunk_id": chunk.id,
                "chunk_number": chunk.chunk_index,
                "page": chunk.page,
                "section": chunk.section,
                "snippet": best_snippet(question, chunk.text),
                "score": round(float(score), 4),
            }
        )
    return RagResult(
        text=result.text,
        citations=citations,
        tokens=result.tokens + q_tokens,
        provider=result.provider,
        note=result.note,
    )


def count_ready_docs(db: Session, user_id: int) -> int:
    return db.execute(
        select(func.count()).select_from(Document).where(Document.user_id == user_id, Document.status == "ready")
    ).scalar_one()
