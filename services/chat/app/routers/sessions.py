"""Session CRUD: list, create, rename/switch model, delete, fetch messages."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from .. import config
from ..database import ChatSession, SessionLocal, new_id

router = APIRouter(prefix="/api", tags=["sessions"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class SessionCreate(BaseModel):
    name: str = ""
    model: str = ""


class SessionPatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=200)


def _get(db: Session, session_id: str) -> ChatSession:
    sess = db.get(ChatSession, session_id)
    if not sess:
        raise HTTPException(404, "Session not found")
    return sess


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db)):
    rows = (
        db.query(ChatSession)
        .order_by(desc(func.coalesce(ChatSession.last_message_at, ChatSession.created_at)))
        .all()
    )
    return [s.public() for s in rows]


@router.post("/sessions", status_code=201)
def create_session(body: SessionCreate, db: Session = Depends(get_db)):
    sess = ChatSession(id=new_id(), name=body.name.strip(), model=body.model.strip() or config.DEFAULT_MODEL)
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return sess.public()


@router.get("/sessions/{session_id}")
def get_session(session_id: str, db: Session = Depends(get_db)):
    sess = _get(db, session_id)
    return {**sess.public(), "messages": [m.public() for m in sess.messages]}


@router.patch("/sessions/{session_id}")
def patch_session(session_id: str, body: SessionPatch, db: Session = Depends(get_db)):
    sess = _get(db, session_id)
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "Name cannot be empty")
        sess.name = name
        sess.titled = True  # a manual rename must not be overwritten by auto-title
    if body.model is not None and body.model.strip():
        sess.model = body.model.strip()
    db.commit()
    db.refresh(sess)
    return sess.public()


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, db: Session = Depends(get_db)):
    sess = _get(db, session_id)
    db.delete(sess)
    db.commit()
    return None


@router.delete("/sessions", status_code=204)
def delete_all_sessions(db: Session = Depends(get_db)):
    db.query(ChatSession).delete()
    db.commit()
    return None
