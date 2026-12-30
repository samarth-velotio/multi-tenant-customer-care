from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Tenant
from app.db.session import tenant_session


async def find_tenant(engine: AsyncEngine, tenant_id: UUID) -> Tenant | None:
    async with tenant_session(engine, tenant_id) as session:
        return await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
