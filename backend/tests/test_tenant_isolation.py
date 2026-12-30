"""Every check here runs as the app's restricted role. The owner only sets up and verifies."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import Engine, delete, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import Session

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
from app.db.session import tenant_session
from tests.conftest import DatabaseUrls, SeededTenant, make_rows

pytestmark = pytest.mark.db

TENANT_MODELS = sorted(TenantOwned.__subclasses__(), key=lambda model: model.__name__)
each_table = pytest.mark.parametrize("model", TENANT_MODELS, ids=lambda model: model.__tablename__)

LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


async def visible_tenants(session: AsyncSession, model: type[TenantOwned]) -> set[UUID]:
    """The tenants whose rows a query sees when it forgets its tenant filter."""
    return set(await session.scalars(select(model.tenant_id)))


@each_table
async def test_unfiltered_read_returns_only_own_rows(
    model: type[TenantOwned],
    app_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        rows = (await session.scalars(select(model))).all()
        other = await session.scalar(select(model).where(model.id == tenant_b.rows[model]))

    assert [row.id for row in rows] == [tenant_a.rows[model]]
    assert other is None


@each_table
async def test_unfiltered_update_changes_only_own_rows(
    model: type[TenantOwned],
    app_engine: AsyncEngine,
    owner_engine: Engine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        changed = await session.scalars(
            update(model).values(created_at=LONG_AGO).returning(model.id)
        )
        assert changed.all() == [tenant_a.rows[model]]
        await session.commit()

    with Session(owner_engine) as owner:
        assert owner.get_one(model, tenant_a.rows[model]).created_at == LONG_AGO
        assert owner.get_one(model, tenant_b.rows[model]).created_at != LONG_AGO


async def test_unfiltered_delete_removes_only_own_rows(
    app_engine: AsyncEngine,
    owner_engine: Engine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    children_first = list(reversed(tenant_a.rows))
    assert set(children_first) == set(TENANT_MODELS)

    async with tenant_session(app_engine, tenant_a.id) as session:
        for model in children_first:
            deleted = await session.scalars(delete(model).returning(model.id))
            assert deleted.all() == [tenant_a.rows[model]]
        await session.commit()

    with Session(owner_engine) as owner:
        for model in TENANT_MODELS:
            assert owner.get(model, tenant_a.rows[model]) is None
            assert owner.get(model, tenant_b.rows[model]) is not None


@each_table
async def test_delete_by_id_cannot_reach_another_tenant(
    model: type[TenantOwned],
    app_engine: AsyncEngine,
    owner_engine: Engine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        deleted = await session.scalars(
            delete(model).where(model.id == tenant_b.rows[model]).returning(model.id)
        )
        assert deleted.all() == []
        await session.commit()

    with Session(owner_engine) as owner:
        assert owner.get(model, tenant_b.rows[model]) is not None


@each_table
async def test_cannot_insert_for_another_tenant(
    model: type[TenantOwned],
    app_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    row = make_rows(
        tenant_b.id,
        document_id=tenant_b.rows[Document],
        conversation_id=tenant_b.rows[Conversation],
    )[model]

    async with tenant_session(app_engine, tenant_a.id) as session:
        session.add(row)
        with pytest.raises(ProgrammingError, match="row-level security"):
            await session.flush()


@each_table
async def test_can_insert_own_rows(
    model: type[TenantOwned], app_engine: AsyncEngine, tenant_a: SeededTenant
) -> None:
    """Shows that the inserts refused above fail because of the tenant alone."""
    row = make_rows(
        tenant_a.id,
        document_id=tenant_a.rows[Document],
        conversation_id=tenant_a.rows[Conversation],
    )[model]

    async with tenant_session(app_engine, tenant_a.id) as session:
        session.add(row)
        await session.commit()


@each_table
async def test_cannot_move_a_row_to_another_tenant(
    model: type[TenantOwned],
    app_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        with pytest.raises(ProgrammingError, match="row-level security"):
            await session.execute(
                update(model).where(model.id == tenant_a.rows[model]).values(tenant_id=tenant_b.id)
            )


@pytest.mark.parametrize("model", [Chunk, Message, Ticket, Usage])
async def test_cannot_point_at_another_tenants_row(
    model: type[TenantOwned],
    app_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    row = make_rows(
        tenant_a.id,
        document_id=tenant_b.rows[Document],
        conversation_id=tenant_b.rows[Conversation],
    )[model]

    async with tenant_session(app_engine, tenant_a.id) as session:
        session.add(row)
        with pytest.raises(IntegrityError, match="violates foreign key constraint"):
            await session.flush()


@each_table
async def test_without_a_tenant_nothing_is_readable_or_writable(
    model: type[TenantOwned], app_engine: AsyncEngine, tenant_a: SeededTenant
) -> None:
    async with AsyncSession(app_engine) as session:
        assert (await session.scalars(select(model))).all() == []
        assert (await session.scalars(select(Tenant))).all() == []

        session.add(
            make_rows(
                tenant_a.id,
                document_id=tenant_a.rows[Document],
                conversation_id=tenant_a.rows[Conversation],
            )[model]
        )
        with pytest.raises(ProgrammingError, match="row-level security"):
            await session.flush()


async def test_tenants_table_shows_only_the_current_tenant(
    app_engine: AsyncEngine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        assert (await session.scalars(select(Tenant.id))).all() == [tenant_a.id]


@pytest.mark.parametrize(
    "statement",
    [insert(Tenant).values(name="New"), update(Tenant).values(name="New"), delete(Tenant)],
    ids=["insert", "update", "delete"],
)
async def test_app_cannot_change_tenants(
    statement: object, app_engine: AsyncEngine, tenant_a: SeededTenant
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        with pytest.raises(ProgrammingError, match="permission denied for table tenants"):
            await session.execute(statement)  # type: ignore[call-overload]


@pytest.fixture
async def single_connection_engine(database: DatabaseUrls) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database.app, pool_size=1, max_overflow=0)
    yield engine
    await engine.dispose()


@pytest.mark.parametrize("ending", ["commit", "rollback", "error"])
async def test_pooled_connection_does_not_keep_the_tenant(
    ending: str,
    single_connection_engine: AsyncEngine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
) -> None:
    connection_id = select(func.pg_backend_pid())

    async with tenant_session(single_connection_engine, tenant_a.id) as session:
        first = await session.scalar(connection_id)
        assert await visible_tenants(session, Message) == {tenant_a.id}
        if ending == "commit":
            await session.commit()
        elif ending == "rollback":
            await session.rollback()
        else:
            with pytest.raises(ProgrammingError):
                await session.execute(text("SELECT * FROM missing_table"))

    async with AsyncSession(single_connection_engine) as session:
        assert await session.scalar(connection_id) == first
        assert await visible_tenants(session, Message) == set()

    async with tenant_session(single_connection_engine, tenant_b.id) as session:
        assert await session.scalar(connection_id) == first
        assert await visible_tenants(session, Message) == {tenant_b.id}


async def test_session_keeps_its_tenant_after_a_commit(
    app_engine: AsyncEngine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    async with tenant_session(app_engine, tenant_a.id) as session:
        assert await visible_tenants(session, Message) == {tenant_a.id}
        await session.commit()
        assert await visible_tenants(session, Message) == {tenant_a.id}


async def test_app_role_cannot_bypass_row_level_security(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as connection:
        role = (
            await connection.execute(
                text(
                    "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                    "FROM pg_roles WHERE rolname = current_user"
                )
            )
        ).one()
        owned = await connection.scalar(
            text("SELECT count(*) FROM pg_class WHERE pg_has_role(relowner, 'MEMBER')")
        )

    assert tuple(role) == ("customer_care_app", False, False, False, False)
    assert owned == 0


async def test_every_table_is_protected(app_engine: AsyncEngine) -> None:
    """Fails when a later migration adds a table without tenant isolation."""
    async with app_engine.connect() as connection:
        tables = (
            await connection.execute(
                text("""
                    SELECT c.relname AS name,
                           c.relrowsecurity AS has_rls,
                           EXISTS (SELECT FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy,
                           EXISTS (
                               SELECT FROM pg_attribute a
                               WHERE a.attrelid = c.oid AND a.attname = 'tenant_id'
                                 AND a.attnotnull AND NOT a.attisdropped
                           ) AS has_tenant_id
                    FROM pg_class c
                    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
                      AND c.relname <> 'alembic_version'
                """)
            )
        ).all()

    assert {table.name for table in tables} == {
        "tenants",
        *(model.__tablename__ for model in TENANT_MODELS),
    }
    assert [table.name for table in tables if not (table.has_rls and table.has_policy)] == []
    assert [table.name for table in tables if not table.has_tenant_id] == ["tenants"]
