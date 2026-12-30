import asyncio
from typing import cast

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import Engine, make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.session import build_engine, get_engine
from app.main import app
from app.services import health
from tests.conftest import DatabaseUrls


async def get_health(database_url: str) -> Response:
    engine = build_engine(database_url)
    app.dependency_overrides[get_engine] = lambda: engine
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/api/health")
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_health_reports_unreachable_database() -> None:
    # Nothing listens on port 1, so the connection is refused at once.
    response = await get_health("postgresql+psycopg://nobody:secret@127.0.0.1:1/none")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unreachable"}


async def test_health_does_not_wait_for_a_frozen_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server_resumes = asyncio.Event()

    class FrozenEngine:
        def connect(self) -> FrozenEngine:
            return self

        async def __aenter__(self) -> None:
            try:
                await server_resumes.wait()
            except asyncio.CancelledError:
                # Like psycopg, stay busy after being cancelled.
                await server_resumes.wait()
                raise

        async def __aexit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)

    try:
        async with asyncio.timeout(2):
            result = await health.check_database(cast(AsyncEngine, FrozenEngine()))
    finally:
        server_resumes.set()

    assert result == "unreachable"


@pytest.mark.db
async def test_health_ok_with_migrated_database(database: DatabaseUrls) -> None:
    response = await get_health(database.app)

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


@pytest.mark.db
async def test_health_reports_a_role_that_bypasses_row_level_security(
    database: DatabaseUrls,
) -> None:
    response = await get_health(database.owner)

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unsafe_role"}


@pytest.mark.db
async def test_health_reports_a_role_that_owns_a_table(
    database: DatabaseUrls, owner_engine: Engine
) -> None:
    with owner_engine.begin() as owner:
        owner.execute(text("ALTER TABLE messages OWNER TO customer_care_app"))
    try:
        response = await get_health(database.app)
    finally:
        with owner_engine.begin() as owner:
            owner.execute(text("ALTER TABLE messages OWNER TO CURRENT_USER"))
            owner.execute(
                text("GRANT SELECT, INSERT, UPDATE, DELETE ON messages TO customer_care_app")
            )

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unsafe_role"}


@pytest.mark.db
async def test_health_reports_missing_vector_extension(database: DatabaseUrls) -> None:
    # The server's default "postgres" database never gets our migrations.
    url = make_url(database.app).set(database="postgres")

    response = await get_health(url.render_as_string(hide_password=False))

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "missing_vector_extension"}
