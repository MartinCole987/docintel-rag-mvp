from __future__ import annotations

import hashlib
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import SessionLocal, get_db
from ..deps import get_current_user
from ..models import Chunk, Document, UsageEvent, User
from ..schemas import ChunkOut, DocumentDetail, DocumentOut
from ..services.chunking import chunk_document, estimate_tokens
from ..services.embeddings import get_embedder
from ..services.parsing import DocumentParseError, file_extension, parse_document

router = APIRouter(prefix="/api/documents", tags=["documents"])
settings = get_settings()
log = logging.getLogger("documents")


def _to_out(doc: Document) -> DocumentOut:
    out = DocumentOut.model_validate(doc)
    out.needs_reindex = doc.status == "ready" and doc.embedding_model != get_embedder().model_id
    return out


def _owned_document(db: Session, user: User, doc_id: int) -> Document:
    doc = db.execute(
        select(Document).where(Document.id == doc_id, Document.user_id == user.id)
    ).scalar_one_or_none()
    if doc is None:  # 404 (not 403) so we never reveal other users' ids
        raise HTTPException(404, "Document not found.")
    return doc


def embed_document_task(doc_id: int) -> None:
    """Background job: embed all chunks of a document and flip its status to ready/failed."""
    db = SessionLocal()
    try:
        doc = db.get(Document, doc_id)
        if doc is None:
            return
        embedder = get_embedder()
        try:
            chunks = list(
                db.execute(select(Chunk).where(Chunk.document_id == doc_id).order_by(Chunk.chunk_index)).scalars()
            )
            vectors = embedder.embed_documents([c.text for c in chunks])
            for c, v in zip(chunks, vectors):
                c.embedding = v
                c.embedding_model = embedder.model_id
            doc.embedding_model = embedder.model_id
            doc.status = "ready"
            doc.error = None
            db.add(UsageEvent(user_id=doc.user_id, kind="embed", tokens=sum(c.token_estimate for c in chunks)))
        except Exception as exc:  # noqa: BLE001
            log.exception("Embedding failed for document %s", doc_id)
            db.rollback()
            doc = db.get(Document, doc_id)
            if doc is not None:
                doc.status = "failed"
                doc.error = f"Indexing failed: {str(exc)[:300]}"
        db.commit()
    finally:
        db.close()


@router.post("/upload", response_model=DocumentOut, status_code=201)
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    if not filename:
        raise HTTPException(400, "No file was provided.")
    ext = file_extension(filename)
    if ext not in ("pdf", "docx", "txt"):
        raise HTTPException(
            415, f"Unsupported file type '.{ext}'. Please upload a PDF, DOCX or TXT file." if ext
            else "Unsupported file: missing extension. Please upload a PDF, DOCX or TXT file."
        )

    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, f"File is too large. The maximum size is {settings.max_upload_mb} MB.")

    digest = hashlib.sha256(data).hexdigest()
    dup = db.execute(
        select(Document).where(Document.user_id == user.id, Document.content_hash == digest)
    ).scalar_one_or_none()
    if dup:
        raise HTTPException(409, f"This file was already uploaded as '{dup.filename}'.")

    try:  # parsing is fast, so corrupted files fail immediately with a clear message
        parsed = parse_document(filename, data)
    except DocumentParseError as exc:
        raise HTTPException(422, str(exc)) from exc

    chunks = chunk_document(parsed.units, settings.chunk_size, settings.chunk_overlap)
    if not chunks:
        raise HTTPException(422, "No readable text was found in this file.")

    doc = Document(
        user_id=user.id,
        filename=filename,
        file_type=parsed.file_type,
        size_bytes=len(data),
        content_hash=digest,
        page_count=parsed.page_count,
        chunk_count=len(chunks),
        char_count=parsed.char_count,
        status="processing",
    )
    doc.chunks = [
        Chunk(
            user_id=user.id,
            chunk_index=c.chunk_index,
            page=c.page,
            section=c.section,
            text=c.text,
            token_estimate=estimate_tokens(c.text),
        )
        for c in chunks
    ]
    db.add(doc)
    db.add(UsageEvent(user_id=user.id, kind="upload", tokens=0))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This file was already uploaded.")
    background.add_task(embed_document_task, doc.id)
    return _to_out(doc)


@router.get("", response_model=list[DocumentOut])
def list_documents(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    docs = db.execute(
        select(Document).where(Document.user_id == user.id).order_by(Document.created_at.desc(), Document.id.desc())
    ).scalars()
    return [_to_out(d) for d in docs]


@router.get("/{doc_id}", response_model=DocumentDetail)
def get_document(
    doc_id: int,
    include_chunks: bool = True,
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=1000),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    doc = _owned_document(db, user, doc_id)
    out = DocumentDetail.model_validate(_to_out(doc).model_dump())
    out.chunks_total = doc.chunk_count
    if include_chunks:
        rows = db.execute(
            select(Chunk)
            .where(Chunk.document_id == doc.id, Chunk.user_id == user.id)
            .order_by(Chunk.chunk_index)
            .offset(offset)
            .limit(limit)
        ).scalars()
        out.chunks = [ChunkOut.model_validate(c) for c in rows]
    return out


@router.get("/{doc_id}/chunks/{chunk_id}", response_model=ChunkOut)
def get_chunk(
    doc_id: int, chunk_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    chunk = db.execute(
        select(Chunk).where(Chunk.id == chunk_id, Chunk.document_id == doc_id, Chunk.user_id == user.id)
    ).scalar_one_or_none()
    if chunk is None:
        raise HTTPException(404, "Chunk not found.")
    return chunk


@router.post("/{doc_id}/reindex", response_model=DocumentOut, status_code=202)
def reindex_document(
    doc_id: int,
    background: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Re-embed a document (e.g. after adding an API key / switching embedding provider)."""
    doc = _owned_document(db, user, doc_id)
    doc.status = "processing"
    doc.error = None
    db.commit()
    background.add_task(embed_document_task, doc.id)
    return _to_out(doc)


@router.delete("/{doc_id}", status_code=204)
def delete_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = _owned_document(db, user, doc_id)
    db.delete(doc)  # chunks (and their vectors) are removed via cascade
    db.commit()
