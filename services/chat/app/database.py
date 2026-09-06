"""SQLAlchemy engine, session factory and models.

Two tables: ``sessions`` (one per conversation) and ``messages``. Anything
about a message that is not its text -- the model's thinking, timings, whether
the reply was cut short -- lives in the JSON ``meta`` column, so the schema does
not have to change every time a new kind of detail is recorded.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, create_engine, event
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from .config import DB_PATH

Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False}, future=True
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_id() -> str:
    return uuid.uuid4().hex


class ChatSession(Base):
    __tablename__ = "sessions"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False, default="")
    model = Column(String, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    # Bumped only when a message is stored, so "last active" sorting is not
    # disturbed by renames or by merely opening a chat.
    last_message_at = Column(DateTime, nullable=True)
    message_count = Column(Integer, default=0, nullable=False)
    # True once the LLM has produced a title; stops the placeholder from being
    # replaced again and lets a manual rename stick.
    titled = Column(Boolean, default=False, nullable=False)

    messages = relationship(
        "ChatMessage", back_populates="session", cascade="all, delete-orphan",
        order_by="ChatMessage.created_at",
    )

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "model": self.model,
            "created_at": self.created_at.isoformat() + "Z",
            "updated_at": self.updated_at.isoformat() + "Z",
            "last_message_at": (self.last_message_at.isoformat() + "Z") if self.last_message_at else None,
            "message_count": self.message_count,
        }


class ChatMessage(Base):
    __tablename__ = "messages"

    id = Column(String, primary_key=True)
    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String, nullable=False)  # "user" | "assistant"
    content = Column(Text, nullable=False, default="")
    meta = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, default=utcnow, nullable=False)

    session = relationship("ChatSession", back_populates="messages")

    __table_args__ = (Index("ix_messages_session_time", "session_id", "created_at"),)

    @property
    def metadata_dict(self) -> dict:
        try:
            return json.loads(self.meta or "{}")
        except ValueError:
            return {}

    def public(self) -> dict:
        return {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "meta": self.metadata_dict,
            "created_at": self.created_at.isoformat() + "Z",
        }


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
