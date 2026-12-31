from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings, get_settings
from app.db.models import Tenant
from app.db.session import get_engine
from app.services.tenants import find_tenant

router = APIRouter()


def _unauthorized() -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, "No valid tenant")


def get_requested_tenant_id(
    settings: Annotated[Settings, Depends(get_settings)],
    x_dev_tenant_id: Annotated[str | None, Header()] = None,
) -> UUID:
    """Dev-only tenant switch. Real logins replace it, so other environments get 401."""
    if settings.app_env != "local" or x_dev_tenant_id is None:
        raise _unauthorized()
    try:
        return UUID(x_dev_tenant_id)
    except ValueError:
        raise _unauthorized() from None


async def get_current_tenant(
    tenant_id: Annotated[UUID, Depends(get_requested_tenant_id)],
    engine: Annotated[AsyncEngine, Depends(get_engine)],
) -> Tenant:
    tenant = await find_tenant(engine, tenant_id)
    if tenant is None:
        raise _unauthorized()
    return tenant


class TenantResponse(BaseModel):
    id: UUID
    name: str


@router.get("/tenant")
async def read_tenant(tenant: Annotated[Tenant, Depends(get_current_tenant)]) -> TenantResponse:
    return TenantResponse(id=tenant.id, name=tenant.name)
