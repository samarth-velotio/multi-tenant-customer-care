from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.session import get_engine
from app.services.health import DatabaseStatus, check_database

router = APIRouter()


class HealthResponse(BaseModel):
    status: Literal["ok", "error"]
    database: DatabaseStatus


@router.get("/health", responses={503: {"model": HealthResponse}})
async def health(
    response: Response, engine: Annotated[AsyncEngine, Depends(get_engine)]
) -> HealthResponse:
    database = await check_database(engine)
    if database != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="error", database=database)
    return HealthResponse(status="ok", database=database)
