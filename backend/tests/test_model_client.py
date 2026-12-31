import asyncio
import logging
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Conversation, Usage
from app.db.session import tenant_session
from app.llm import client as client_module
from app.llm.client import (
    CallContext,
    Message,
    ModelCallFailed,
    Prompt,
    PromptChunk,
    StructuredOutput,
    build_provider,
)
from app.llm.tokens import estimate_tokens
from app.llm.usage import usage_recorder
from tests.conftest import SeededTenant
from tests.fake_models import (
    FakeModels,
    FakeReply,
    disconnects,
    embeds,
    fails,
    fake_settings,
    refuses,
    says,
    times_out,
)

CUSTOMER_TEXT = "my number is 9876543210"
CONTEXT = CallContext(tenant_id=uuid4(), step="classify", prompt_version="v1")
PROMPT = Prompt("Classify the message.", [Message("user", CUSTOMER_TEXT)])


class Intent(StructuredOutput):
    intent: str
    urgent: bool


VALID = '{"intent": "order", "urgent": false}'


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "RETRY_DELAY_SECONDS", 0)


async def failure_of(models: FakeModels, prompt: Prompt = PROMPT) -> str:
    with pytest.raises(ModelCallFailed) as failure:
        await models.client.structured(CONTEXT, "router", prompt, Intent)
    return failure.value.reason


# Requests


async def test_chat_sends_a_safe_request_and_returns_the_text() -> None:
    models = FakeModels(says("Hello"))

    reply = await models.client.chat(CONTEXT, "reply", PROMPT)

    assert reply.value == "Hello"
    assert models.requests == [
        {
            "model": "fake-reply",
            "instructions": "Classify the message.",
            "input": [{"role": "user", "content": CUSTOMER_TEXT}],
            "max_output_tokens": 1024,
            "truncation": "disabled",
            "store": False,
        }
    ]


async def test_optional_settings_are_sent_only_when_set_and_per_role() -> None:
    models = FakeModels(
        says("a"),
        says("b"),
        llm_temperature=0.0,
        router_reasoning_effort="none",
        reply_reasoning_effort="low",
    )

    await models.client.chat(CONTEXT, "router", PROMPT)
    await models.client.chat(CONTEXT, "reply", PROMPT)

    router, reply = models.requests
    assert (router["model"], router["reasoning"]) == ("fake-router", {"effort": "none"})
    assert (reply["model"], reply["reasoning"]) == ("fake-reply", {"effort": "low"})
    assert router["temperature"] == reply["temperature"] == 0


async def test_structured_output_sends_a_strict_schema() -> None:
    models = FakeModels(says(VALID))

    reply = await models.client.structured(CONTEXT, "router", PROMPT, Intent)

    assert reply.value == Intent(intent="order", urgent=False)
    sent = models.requests[0]["text"]["format"]
    assert sent["type"] == "json_schema"
    assert sent["strict"] is True
    assert sent["schema"]["additionalProperties"] is False
    assert sent["schema"]["required"] == ["intent", "urgent"]


def test_the_provider_has_no_hidden_retries() -> None:
    provider = build_provider(fake_settings(llm_timeout_seconds=7))

    assert provider.max_retries == 0
    assert provider.timeout == 7


def test_blank_optional_settings_count_as_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_TEMPERATURE", "")
    monkeypatch.setenv("REPLY_REASONING_EFFORT", "")

    settings = Settings(_env_file=None, **_required_settings())

    assert settings.llm_temperature is None
    assert settings.reply_reasoning_effort is None


def _required_settings() -> dict[str, Any]:
    chosen = fake_settings()
    names = [name for name, field in Settings.model_fields.items() if field.is_required()]
    return {name: getattr(chosen, name) for name in names}


# Retries and failures


async def test_invalid_output_is_retried_once_with_the_problem() -> None:
    models = FakeModels(says('{"intent": "order"}'), says(VALID))

    reply = await models.client.structured(CONTEXT, "router", PROMPT, Intent)

    assert reply.value.intent == "order"
    assert models.results == ["invalid_output", "ok"]
    first, second = (request["input"] for request in models.requests)
    assert second[:-1] == first
    assert "urgent: Field required" in second[-1]["content"]


@pytest.mark.parametrize(
    "bad", ["not json", "", '{"intent": "order", "urgent": false, "extra": 1}']
)
async def test_invalid_output_twice_fails(bad: str) -> None:
    models = FakeModels(says(bad), says(bad))

    assert await failure_of(models) == "invalid_output"
    assert models.results == ["invalid_output", "invalid_output"]


async def test_empty_chat_reply_is_not_an_answer() -> None:
    models = FakeModels(says(" "), says(""))

    with pytest.raises(ModelCallFailed, match="invalid_output"):
        await models.client.chat(CONTEXT, "reply", PROMPT)


@pytest.mark.parametrize(
    ("reply", "result"),
    [
        (fails(429), "rate_limited"),
        (fails(503), "unavailable"),
        (disconnects, "unavailable"),
    ],
)
async def test_passing_failures_are_retried_once(reply: FakeReply, result: str) -> None:
    models = FakeModels(reply, says(VALID))
    await models.client.structured(CONTEXT, "router", PROMPT, Intent)
    assert models.results == [result, "ok"]

    models = FakeModels(reply, reply)
    assert await failure_of(models) == result
    assert models.results == [result, result]


@pytest.mark.parametrize(
    ("reply", "result"),
    [
        (times_out, "timeout"),
        (refuses(), "refused"),
        (says("", status="incomplete", incomplete_reason="content_filter"), "refused"),
        (says(VALID, status="incomplete", incomplete_reason="max_output_tokens"), "cut_off"),
        # Ollama reports a reply that hit the limit as completed.
        (says(VALID, output_tokens=1024), "cut_off"),
        (says("", status="failed"), "provider_error"),
        (fails(400), "provider_error"),
        (fails(401), "provider_error"),
        (lambda _: httpx2.Response(200, text="<html>"), "provider_error"),
    ],
)
async def test_other_failures_are_not_retried(reply: FakeReply, result: str) -> None:
    models = FakeModels(reply)

    assert await failure_of(models) == result
    assert models.results == [result]


async def test_a_provider_that_never_answers_times_out() -> None:
    async def hang(_: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError

    models = FakeModels(hang, llm_timeout_seconds=0.05)  # type: ignore[arg-type]

    async with asyncio.timeout(2):
        assert await failure_of(models) == "timeout"
    assert models.results == ["timeout"]


async def test_failures_do_not_log_or_raise_message_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    models = FakeModels(
        says(f'{{"intent": "{CUSTOMER_TEXT}"}}'), fails(400, f"Bad input: {CUSTOMER_TEXT}")
    )

    with pytest.raises(ModelCallFailed) as failure:
        await models.client.structured(CONTEXT, "router", PROMPT, Intent)

    assert CUSTOMER_TEXT not in caplog.text
    assert CUSTOMER_TEXT not in str(failure.value)
    assert failure.value.__context__ is None


# Prompt length


def chunks_of(tokens: int, count: int) -> list[PromptChunk]:
    return [PromptChunk(uuid4(), "abcde" * (tokens // 2)) for _ in range(count)]


async def test_lowest_ranked_chunks_are_dropped_and_recorded() -> None:
    chunks = chunks_of(tokens=500, count=5)
    ids = [chunk.id for chunk in chunks]
    models = FakeModels(says("Yes"), llm_context_tokens=3000)

    reply = await models.client.chat(
        CONTEXT,
        "reply",
        Prompt("Answer.", [Message("user", "Hi"), Message("user", "Returns?")], chunks),
    )

    assert (reply.chunk_ids, reply.dropped_chunk_ids) == (ids[:3], ids[3:])
    assert (models.usage[0].chunk_ids, models.usage[0].dropped_chunk_ids) == (ids[:3], ids[3:])
    contents = [message["content"] for message in models.requests[0]["input"]]
    assert contents == ["Hi", "\n\n".join(c.text for c in chunks[:3]), "Returns?"]


async def test_all_chunks_are_kept_when_they_fit() -> None:
    chunks = chunks_of(tokens=500, count=5)
    models = FakeModels(says("Yes"))

    reply = await models.client.chat(CONTEXT, "reply", Prompt("", [Message("user", "?")], chunks))

    assert len(reply.chunk_ids) == 5
    assert reply.dropped_chunk_ids == []


@pytest.mark.parametrize(
    "prompt",
    [
        Prompt("Answer.", [Message("user", "abcde" * 5000)]),
        Prompt("Answer.", [Message("user", "Returns?")], chunks_of(tokens=9000, count=1)),
    ],
    ids=["message", "only chunk"],
)
async def test_a_prompt_that_cannot_fit_is_never_sent(prompt: Prompt) -> None:
    models = FakeModels()

    assert await failure_of(models, prompt) == "prompt_too_long"
    assert models.requests == []
    assert models.usage == []


@pytest.mark.parametrize(
    ("text", "tokens"), [("", 0), ("return", 3), ("12345", 5), ("₹1,499.", 8), ("नमस्ते", 9)]
)
def test_token_estimate(text: str, tokens: int) -> None:
    assert estimate_tokens(text) == tokens


# Embeddings


async def test_embeddings_request_the_dimensions_and_keep_the_order() -> None:
    models = FakeModels(embeds([1.0] * 1024, [2.0] * 1024))

    result = await models.client.embed(CONTEXT, ["first", "second"])

    assert result.model == "fake-embedding"
    assert [vector[0] for vector in result.vectors] == [1.0, 2.0]
    assert models.requests[0]["dimensions"] == 1024
    assert models.requests[0]["input"] == ["first", "second"]
    assert models.results == ["ok"]


@pytest.mark.parametrize(
    "reply",
    [embeds([1.0] * 1024, [1.0] * 768), embeds([1.0] * 1024)],
    ids=["short vector", "missing vector"],
)
async def test_wrong_embeddings_are_refused(reply: FakeReply) -> None:
    models = FakeModels(reply)

    with pytest.raises(ModelCallFailed, match="wrong_dimensions"):
        await models.client.embed(CONTEXT, ["first", "second"])
    assert models.results == ["wrong_dimensions"]
    assert models.usage[0].input_tokens == 100


async def test_text_too_long_to_embed_is_never_sent() -> None:
    models = FakeModels()

    with pytest.raises(ModelCallFailed, match="prompt_too_long"):
        await models.client.embed(CONTEXT, ["fine", "abcde" * 5000])
    assert models.requests == []


# Usage rows


@pytest.mark.db
async def test_each_attempt_is_saved_for_its_tenant_only(
    app_engine: AsyncEngine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    conversation_id = tenant_a.rows[Conversation]
    context = CallContext(tenant_a.id, "answer", conversation_id, "v1")
    chunks = chunks_of(tokens=500, count=5)
    models = FakeModels(
        fails(503), says("Yes"), record=usage_recorder(app_engine), llm_context_tokens=3000
    )

    await models.client.chat(context, "reply", Prompt("", [Message("user", CUSTOMER_TEXT)], chunks))

    mine = select(Usage).where(Usage.step == "answer").order_by(Usage.id)
    async with tenant_session(app_engine, tenant_a.id) as session:
        failed, ok = (await session.scalars(mine)).all()
    async with tenant_session(app_engine, tenant_b.id) as session:
        assert (await session.scalars(mine)).all() == []

    assert (failed.result, failed.input_tokens, failed.output_tokens) == ("unavailable", 0, 0)
    assert (ok.result, ok.input_tokens, ok.output_tokens) == ("ok", 100, 10)
    for row in (failed, ok):
        assert row.tenant_id == tenant_a.id
        assert row.conversation_id == conversation_id
        assert (row.model, row.prompt_version) == ("fake-reply", "v1")
        assert row.latency_ms >= 0
        assert row.chunk_ids == [chunk.id for chunk in chunks[:3]]
        assert row.dropped_chunk_ids == [chunk.id for chunk in chunks[3:]]


@pytest.mark.db
async def test_a_failed_save_is_logged_and_the_answer_is_kept(
    app_engine: AsyncEngine,
    owner_engine: Engine,
    tenant_a: SeededTenant,
    tenant_b: SeededTenant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Another tenant's conversation, which the foreign key refuses.
    context = CallContext(tenant_a.id, "answer", tenant_b.rows[Conversation])
    models = FakeModels(says("Yes"), record=usage_recorder(app_engine))

    reply = await models.client.chat(context, "reply", PROMPT)

    assert reply.value == "Yes"
    assert "Usage row not saved (IntegrityError)" in caplog.text
    assert str(tenant_a.id) in caplog.text
    assert "input_tokens=100 output_tokens=10" in caplog.text
    assert CUSTOMER_TEXT not in caplog.text
    with Session(owner_engine) as owner:
        saved = select(Usage).where(Usage.tenant_id == tenant_a.id, Usage.step == "answer")
        assert owner.scalars(saved).all() == []
