from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health, tenant
from app.db.session import get_engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Reads the settings now, so missing config stops startup.
    engine = get_engine()
    yield
    await engine.dispose()


app = FastAPI(title="Customer Care Platform", lifespan=lifespan)
app.include_router(health.router, prefix="/api")
app.include_router(tenant.router, prefix="/api")
