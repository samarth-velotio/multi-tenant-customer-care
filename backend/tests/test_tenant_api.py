from collections.abc import AsyncIterator
from typing import Literal, NoReturn
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings, get_settings
from app.db.session import get_engine
from app.main import app
from tests.conftest import DatabaseUrls, SeededTenant

HEADER = "X-Dev-Tenant-ID"
Environment = Literal["local", "staging", "production"]


def use_environment(app_env: Environment) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(app_env=app_env)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    def no_database() -> NoReturn:
        raise AssertionError("This request must be refused before it reaches the database")

    use_environment("local")
    app.dependency_overrides[get_engine] = no_database
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
async def client_with_database(
    client: AsyncClient, database: DatabaseUrls
) -> AsyncIterator[AsyncClient]:
    # One connection, so every request reuses it.
    engine = create_async_engine(database.app, pool_size=1, max_overflow=0)
    app.dependency_overrides[get_engine] = lambda: engine
    yield client
    await engine.dispose()


@pytest.mark.parametrize("app_env", ["staging", "production"])
async def test_tenant_switch_is_refused_outside_local(
    client: AsyncClient, app_env: Environment
) -> None:
    use_environment(app_env)

    response = await client.get("/api/tenant", headers={HEADER: str(uuid4())})

    assert response.status_code == 401


@pytest.mark.parametrize("headers", [{}, {HEADER: ""}, {HEADER: "store-a"}])
async def test_missing_or_malformed_tenant_is_refused(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.get("/api/tenant", headers=headers)

    assert response.status_code == 401


@pytest.mark.db
async def test_unknown_tenant_is_refused(client_with_database: AsyncClient) -> None:
    response = await client_with_database.get("/api/tenant", headers={HEADER: str(uuid4())})

    assert response.status_code == 401


@pytest.mark.db
async def test_requests_in_a_row_do_not_mix_tenants(
    client_with_database: AsyncClient, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    for tenant, name in [(tenant_a, "Store A"), (tenant_b, "Store B"), (tenant_a, "Store A")]:
        response = await client_with_database.get("/api/tenant", headers={HEADER: str(tenant.id)})

        assert response.status_code == 200
        assert response.json() == {"id": str(tenant.id), "name": name}

    assert (await client_with_database.get("/api/tenant")).status_code == 401
