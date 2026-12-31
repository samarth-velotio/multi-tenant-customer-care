"""Tables as the app sees them. Constraints and policies are in the migrations."""

import json
from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ARRAY, DateTime, Dialect, Uuid, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import UserDefinedType


class Vector(UserDefinedType[list[float]]):
    """A pgvector column. Its text format is the same as a JSON list."""

    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **_: Any) -> str:
        return f"vector({self.dimensions})"

    def bind_processor(self, dialect: Dialect) -> Callable[[list[float] | None], str | None]:
        return lambda value: None if value is None else json.dumps(value)

    def result_processor(
        self, dialect: Dialect, coltype: object
    ) -> Callable[[str | None], list[float] | None]:
        return lambda value: None if value is None else json.loads(value)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("uuidv7()"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Tenant(Base):
    __tablename__ = "tenants"

    name: Mapped[str]


class TenantOwned(Base):
    __abstract__ = True

    tenant_id: Mapped[UUID]


class Document(TenantOwned):
    __tablename__ = "documents"

    name: Mapped[str]
    content_hash: Mapped[str]
    version: Mapped[int]
    effective_date: Mapped[date | None]
    status: Mapped[str]


class Chunk(TenantOwned):
    __tablename__ = "chunks"

    document_id: Mapped[UUID]
    position: Mapped[int]
    section: Mapped[str | None]
    page: Mapped[int | None]
    content: Mapped[str]
    embedding: Mapped[list[float]] = mapped_column(Vector(1024))
    embedding_model: Mapped[str]


class Conversation(TenantOwned):
    __tablename__ = "conversations"


class Message(TenantOwned):
    __tablename__ = "messages"

    conversation_id: Mapped[UUID]
    role: Mapped[str]
    content: Mapped[str]


class Ticket(TenantOwned):
    __tablename__ = "tickets"

    conversation_id: Mapped[UUID]
    reason: Mapped[str]
    summary: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="open")


class Usage(TenantOwned):
    """One row per attempt to call a model. Never holds message text."""

    __tablename__ = "usage"

    conversation_id: Mapped[UUID | None]
    step: Mapped[str]
    model: Mapped[str]
    prompt_version: Mapped[str | None]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    latency_ms: Mapped[int]
    # The chunks that were sent, and those left out because the prompt was too long.
    chunk_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid), server_default="{}")
    dropped_chunk_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid), server_default="{}")
    result: Mapped[str]
