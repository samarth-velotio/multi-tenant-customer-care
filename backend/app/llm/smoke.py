"""Check the configured model provider with real calls. Run with "make smoke".

The same checks must pass on Ollama and OpenAI by changing only .env. On OpenAI it costs money.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import UUID

import openai
from openai import AsyncOpenAI
from psycopg import connect
from sqlalchemy import func, make_url, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import MigrationSettings, Settings, get_settings
from app.db.models import Usage
from app.db.session import build_engine, tenant_session
from app.llm.client import (
    MESSAGE_TOKENS,
    CallContext,
    Message,
    ModelCallFailed,
    ModelClient,
    Prompt,
    StructuredOutput,
    build_provider,
)
from app.llm.tokens import estimate_tokens
from app.llm.usage import usage_recorder

SMOKE_TENANT = UUID("00000000-0000-4000-8000-000000000001")
CONTEXT = CallContext(tenant_id=SMOKE_TENANT, step="smoke")

SAY_OK = "Reply with only the word OK."
POLICY = "Items can be returned within seven days of delivery if they are unused. "
SAMPLES = {
    "English": POLICY * 5,
    "Hindi": "सामान मिलने के सात दिन के भीतर वापस किया जा सकता है, अगर उसका उपयोग नहीं हुआ है। " * 5,
    "Hinglish": "Mera order abhi tak nahi aaya, paise wapas kab milenge bhai? " * 5,
    "Numbers": "| ORD-48213-XK | ₹1,499.00 | 2026-12-31 | +91 98765 43210 | 400076 |\n" * 5,
}


class Triage(StructuredOutput):
    intent: Literal["policy", "order", "human"]
    needs_human: bool


class SmokeFailed(Exception):
    pass


class Smoke:
    def __init__(self, settings: Settings, provider: AsyncOpenAI, engine: AsyncEngine) -> None:
        self.settings = settings
        self.provider = provider
        self.engine = engine
        self.usage: list[Usage] = []
        self.save = usage_recorder(engine)
        self.models = ModelClient(settings, provider, self.record)

    async def record(self, usage: Usage) -> None:
        self.usage.append(usage)
        await self.save(usage)

    async def input_tokens(self, text: str) -> int:
        """The provider's own count for a short request holding this text."""
        await self.models.chat(CONTEXT, "router", Prompt(SAY_OK, [Message("user", text)]))
        return self.usage[-1].input_tokens

    async def chat(self) -> str:
        prompt = Prompt(SAY_OK, [Message("user", "Are you there?")])
        reply = await self.models.chat(CONTEXT, "reply", prompt)
        return repr(reply.value[:40])

    async def structured(self) -> str:
        prompt = Prompt("Classify the customer's message.", [Message("user", "Where is order 7?")])
        reply = await self.models.structured(CONTEXT, "router", prompt, Triage)
        if self.usage[-2].result == "invalid_output":
            raise SmokeFailed("the first answer did not follow the schema")
        return str(reply.value)

    async def embeddings(self) -> str:
        result = await self.models.embed(CONTEXT, ["Return policy", "Delivery time"])
        return f"{len(result.vectors)} vectors of {len(result.vectors[0])}"

    async def estimates(self) -> str:
        around_text = await self.input_tokens(".") - 1
        allowed = estimate_tokens(SAY_OK) + 2 * MESSAGE_TOKENS
        counts = {"Around the text": (allowed, around_text)}
        for name, text in SAMPLES.items():
            actual = await self.input_tokens(text) - around_text
            counts[name] = (estimate_tokens(text), actual)
        summary = ", ".join(f"{name} {e} for {a}" for name, (e, a) in counts.items())
        if any(estimate < actual for estimate, actual in counts.values()):
            raise SmokeFailed(f"an estimate is too low: {summary}")
        return summary

    async def long_prompts(self) -> str:
        """Skips our own limit, to see what the provider does with a long prompt."""
        limit = self.settings.llm_context_tokens
        row = SAMPLES["Numbers"]
        row_tokens = await self.input_tokens(row)

        async def count(tokens: float) -> int:
            """The provider's count for a prompt of about this many tokens."""
            repeats = round(tokens / row_tokens)
            response = await self.provider.responses.create(
                model=self.settings.router_model,
                instructions=SAY_OK,
                input=row * repeats,
                max_output_tokens=16,
                truncation="disabled",
                store=False,
            )
            counted = response.usage.input_tokens if response.usage else 0
            # A little less is normal, because row_tokens includes the text around the row.
            if counted < repeats * row_tokens * 0.8:
                raise SmokeFailed(f"a prompt of about {tokens:.0f} tokens was cut to {counted}")
            return counted

        # Ollama's default on a small machine is 4,096 tokens, which refuses this one.
        try:
            accepted = await count(limit * 0.75)
        except openai.BadRequestError:
            raise SmokeFailed(f"a prompt that fits in {limit} tokens was refused") from None
        try:
            return f"{accepted} and {await count(limit * 1.3)} tokens accepted, nothing cut"
        except openai.BadRequestError:
            return f"{accepted} tokens accepted, a prompt over {limit} refused"

    async def saved_usage(self) -> str:
        ids = [row.id for row in self.usage]
        async with tenant_session(self.engine, SMOKE_TENANT) as session:
            saved = await session.scalar(
                select(func.count())
                .select_from(Usage)
                .where(Usage.tenant_id == SMOKE_TENANT, Usage.id.in_(ids))
            )
        if saved != len(ids):
            raise SmokeFailed(f"{saved} of {len(ids)} rows saved")
        return f"{saved} rows"


def create_smoke_tenant() -> None:
    """The app's role cannot create tenants, so this uses the migration URL."""
    owner = make_url(MigrationSettings().migration_database_url.get_secret_value())
    url = owner.set(drivername="postgresql").render_as_string(hide_password=False)
    with connect(url) as connection:
        connection.execute(
            "INSERT INTO tenants (id, name) VALUES (%s, 'Smoke test') ON CONFLICT DO NOTHING",
            (SMOKE_TENANT,),
        )


async def run(settings: Settings) -> bool:
    engine = build_engine(settings.database_url.get_secret_value())
    provider = build_provider(settings)
    smoke = Smoke(settings, provider, engine)
    checks: list[tuple[str, Callable[[], Awaitable[str]]]] = [
        ("Chat", smoke.chat),
        ("Structured output", smoke.structured),
        ("Embeddings", smoke.embeddings),
        ("Token estimates", smoke.estimates),
        ("Long prompts", smoke.long_prompts),
        ("Usage rows", smoke.saved_usage),
    ]
    passed = True
    for name, check in checks:
        try:
            print(f"PASS  {name}: {await check()}", flush=True)
        except (ModelCallFailed, SmokeFailed, openai.OpenAIError) as error:
            passed = False
            detail = type(error).__name__ if isinstance(error, openai.OpenAIError) else error
            print(f"FAIL  {name}: {detail}", flush=True)
    await provider.close()
    await engine.dispose()
    return passed


def main() -> None:
    settings = get_settings()
    if settings.app_env != "local":
        raise SystemExit("The smoke test runs only with APP_ENV=local.")
    print(f"{settings.llm_base_url}: {settings.router_model}, {settings.reply_model}, ", end="")
    print(settings.embedding_model)
    create_smoke_tenant()
    if not asyncio.run(run(settings)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
