import logging
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Usage
from app.db.session import tenant_session

logger = logging.getLogger(__name__)

RecordUsage = Callable[[Usage], Awaitable[None]]


def usage_recorder(engine: AsyncEngine) -> RecordUsage:
    async def record(usage: Usage) -> None:
        # Its own transaction, so a caller's rollback cannot remove the row.
        try:
            async with tenant_session(engine, usage.tenant_id) as session:
                session.add(usage)
                await session.commit()
        except Exception as error:
            # The customer still gets the answer. Only the error's type is logged, because
            # database errors repeat the values.
            logger.error(
                "Usage row not saved (%s): tenant=%s conversation=%s step=%s model=%s "
                "input_tokens=%s output_tokens=%s latency_ms=%s result=%s",
                type(error).__name__,
                usage.tenant_id,
                usage.conversation_id,
                usage.step,
                usage.model,
                usage.input_tokens,
                usage.output_tokens,
                usage.latency_ms,
                usage.result,
            )

    return record
