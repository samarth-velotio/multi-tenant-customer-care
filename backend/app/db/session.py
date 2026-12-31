from functools import lru_cache
from uuid import UUID

from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import Session, SessionTransaction

from app.config import get_settings


def build_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})


@lru_cache
def get_engine() -> AsyncEngine:
    return build_engine(get_settings().database_url.get_secret_value())


class _TenantSession(Session):
    pass


@event.listens_for(_TenantSession, "after_begin")
def _set_tenant(session: Session, _: SessionTransaction, connection: Connection) -> None:
    # The same as SET LOCAL, which cannot take parameters. It ends with the transaction, so
    # it runs for each one and never stays on a pooled connection.
    connection.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(session.info["tenant_id"])},
    )


def tenant_session(engine: AsyncEngine, tenant_id: UUID) -> AsyncSession:
    """The way to query tenant data. Row-level security limits it to this tenant."""
    return AsyncSession(
        engine,
        sync_session_class=_TenantSession,
        expire_on_commit=False,
        info={"tenant_id": tenant_id},
    )
