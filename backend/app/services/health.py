import asyncio
import logging
from typing import Literal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

DatabaseStatus = Literal["ok", "unreachable", "missing_vector_extension"]

# connect_timeout only covers new connections, not a pooled one that stops responding.
CHECK_TIMEOUT_SECONDS = 3.0

# asyncio keeps only weak references to tasks, so hold them until they finish.
_checks: set[asyncio.Task[DatabaseStatus]] = set()


async def check_database(engine: AsyncEngine) -> DatabaseStatus:
    """Check the connection and pgvector, which also catches a wrong Postgres server."""
    check = asyncio.create_task(_query_database(engine))
    _checks.add(check)
    check.add_done_callback(_checks.discard)

    done, _ = await asyncio.wait({check}, timeout=CHECK_TIMEOUT_SECONDS)
    if not done:
        # Do not await this: psycopg can take 10 more seconds to cancel on a frozen server.
        check.cancel()
        logger.warning("Database health check timed out")
        return "unreachable"
    return check.result()


async def _query_database(engine: AsyncEngine) -> DatabaseStatus:
    try:
        async with engine.connect() as connection:
            found = await connection.scalar(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            )
    except SQLAlchemyError as error:
        logger.warning("Database health check failed: %s", type(error).__name__)
        return "unreachable"
    return "ok" if found else "missing_vector_extension"
