from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models import Conversation, Document, Message, UsageEvent, User, utcnow
from ..schemas import (
    ChatRequest,
    ChatResponse,
    ConversationDetail,
    ConversationOut,
    MessageOut,
)
from ..services.rag import RagError, answer_question

router = APIRouter(prefix="/api", tags=["chat"])


def _owned_conversation(db: Session, user: User, conv_id: int) -> Conversation:
    conv = db.execute(
        select(Conversation).where(Conversation.id == conv_id, Conversation.user_id == user.id)
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(404, "Conversation not found.")
    return conv


def _title_from(message: str) -> str:
    t = " ".join(message.split())
    return t if len(t) <= 60 else t[:57].rstrip() + "..."


@router.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.conversation_id is not None:
        conv = _owned_conversation(db, user, body.conversation_id)
    else:
        conv = Conversation(user_id=user.id, title=_title_from(body.message))
        db.add(conv)
        db.flush()

    if body.document_ids:
        wanted = set(body.document_ids)
        owned = set(
            db.execute(
                select(Document.id).where(Document.user_id == user.id, Document.id.in_(wanted))
            ).scalars()
        )
        if owned != wanted:
            db.rollback()
            raise HTTPException(404, "One or more selected documents were not found.")

    history = list(conv.messages)
    try:
        result = answer_question(
            db,
            user_id=user.id,
            question=body.message,
            history=history,
            document_ids=body.document_ids,
            top_k=body.top_k,
        )
    except RagError as exc:
        db.rollback()
        raise HTTPException(502, str(exc)) from exc

    user_msg = Message(conversation_id=conv.id, role="user", content=body.message)
    content = result.text + (f"\n\n_Note: {result.note}_" if result.note else "")
    assistant_msg = Message(
        conversation_id=conv.id,
        role="assistant",
        content=content,
        citations=result.citations or None,
        provider=result.provider,
        tokens=result.tokens,
    )
    db.add_all([user_msg, assistant_msg])
    db.add(UsageEvent(user_id=user.id, kind="query", tokens=result.tokens))
    conv.updated_at = utcnow()
    db.commit()
    return ChatResponse(
        conversation_id=conv.id,
        conversation_title=conv.title,
        user_message=MessageOut.model_validate(user_msg),
        assistant_message=MessageOut.model_validate(assistant_msg),
        provider=result.provider,
    )


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    counts = (
        select(Message.conversation_id, func.count(Message.id).label("n"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    rows = db.execute(
        select(Conversation, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    ).all()
    out = []
    for conv, n in rows:
        item = ConversationOut.model_validate(conv)
        item.message_count = int(n)
        out.append(item)
    return out


@router.get("/conversations/{conv_id}", response_model=ConversationDetail)
def get_conversation(conv_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _owned_conversation(db, user, conv_id)


@router.delete("/conversations/{conv_id}", status_code=204)
def delete_conversation(conv_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(_owned_conversation(db, user, conv_id))
    db.commit()
