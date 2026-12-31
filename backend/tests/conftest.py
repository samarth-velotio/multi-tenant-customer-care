from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import Session

from app.config import DatabaseSettings, MigrationSettings
from app.db.models import (
    Chunk,
    Conversation,
    Document,
    Message,
    Tenant,
    TenantOwned,
    Ticket,
    Usage,
)
from app.db.session import build_engine

TEST_DATABASE = "customer_care_test"
ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture(autouse=True)
def no_real_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that forgets the fake model client cannot reach Ollama or OpenAI."""
    monkeypatch.setenv("LLM_BASE_URL", "http://models.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "not-a-key")


@dataclass(frozen=True)
class DatabaseUrls:
    app: str  # The restricted role the app uses.
    owner: str  # Bypasses row-level security. Only for setup and for checking results.


@dataclass(frozen=True)
class SeededTenant:
    id: UUID
    rows: dict[type[TenantOwned], UUID]  # One row in every tenant-owned table.


def _with_database(url: str, database: str) -> str:
    return make_url(url).set(database=database).render_as_string(hide_password=False)


@pytest.fixture(scope="session")
def database() -> Iterator[DatabaseUrls]:
    """A new, migrated database for each test run. Development data is never touched."""
    owner_url = MigrationSettings().migration_database_url.get_secret_value()
    urls = DatabaseUrls(
        app=_with_database(DatabaseSettings().database_url.get_secret_value(), TEST_DATABASE),
        owner=_with_database(owner_url, TEST_DATABASE),
    )

    server = create_engine(_with_database(owner_url, "postgres"), isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)"))
        connection.execute(text(f"CREATE DATABASE {TEST_DATABASE}"))

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("MIGRATION_DATABASE_URL", urls.owner)
        command.upgrade(Config(ALEMBIC_INI), "head")

    yield urls

    with server.connect() as connection:
        connection.execute(text(f"DROP DATABASE {TEST_DATABASE} WITH (FORCE)"))
    server.dispose()


@pytest.fixture
def owner_engine(database: DatabaseUrls) -> Iterator[Engine]:
    engine = create_engine(database.owner)
    yield engine
    engine.dispose()


@pytest.fixture
async def app_engine(database: DatabaseUrls) -> AsyncIterator[AsyncEngine]:
    engine = build_engine(database.app)
    yield engine
    await engine.dispose()


def make_rows(
    tenant_id: UUID, *, document_id: UUID | None = None, conversation_id: UUID | None = None
) -> dict[type[TenantOwned], TenantOwned]:
    """One unsaved row for every tenant-owned table, with parents before children."""
    document = Document(
        id=uuid4(),
        tenant_id=tenant_id,
        name=f"policy-{uuid4()}",
        content_hash=str(uuid4()),
        version=1,
        status="active",
    )
    conversation = Conversation(id=uuid4(), tenant_id=tenant_id)
    document_id = document_id or document.id
    conversation_id = conversation_id or conversation.id
    rows: list[TenantOwned] = [
        document,
        conversation,
        Chunk(
            id=uuid4(),
            tenant_id=tenant_id,
            document_id=document_id,
            position=uuid4().int % 1_000_000,
            content="Returns are accepted for 7 days.",
            embedding=[0.5] * 1024,
            embedding_model="fake",
        ),
        Message(
            id=uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            role="customer",
            content="Hello",
        ),
        Ticket(
            id=uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            reason="asked for a person",
            summary="Wants help",
        ),
        Usage(
            id=uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            step="classify",
            model="fake",
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
            chunk_ids=[uuid4()],
            result="ok",
        ),
    ]
    return {type(row): row for row in rows}


def seed_tenant(engine: Engine, name: str) -> SeededTenant:
    tenant = Tenant(id=uuid4(), name=name)
    rows = make_rows(tenant.id)
    seeded = SeededTenant(tenant.id, {model: row.id for model, row in rows.items()})
    with Session(engine) as session:
        for row in (tenant, *rows.values()):
            session.add(row)
            session.flush()
        session.commit()
    return seeded


@pytest.fixture
def tenant_a(owner_engine: Engine) -> SeededTenant:
    return seed_tenant(owner_engine, "Store A")


@pytest.fixture
def tenant_b(owner_engine: Engine) -> SeededTenant:
    return seed_tenant(owner_engine, "Store B")
