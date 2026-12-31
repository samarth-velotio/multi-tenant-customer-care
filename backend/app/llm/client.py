"""The only place that calls a model provider. Ollama and OpenAI differ only in config."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from time import perf_counter
from typing import Any, Literal
from uuid import UUID

import openai
from openai import AsyncOpenAI
from openai.types.responses import Response
from pydantic import BaseModel, ConfigDict, ValidationError

from app.config import Settings, get_settings
from app.db.models import Usage
from app.db.session import get_engine
from app.llm.tokens import estimate_tokens
from app.llm.usage import RecordUsage, usage_recorder

logger = logging.getLogger(__name__)
# At debug level the OpenAI client logs whole requests, including customer messages.
logging.getLogger("openai").setLevel(logging.INFO)

# The router model classifies. The reply model is only for answers.
Role = Literal["router", "reply"]

Result = Literal[
    "ok",
    "invalid_output",
    "cut_off",
    "refused",
    "timeout",
    "rate_limited",
    "unavailable",
    "provider_error",
    "wrong_dimensions",
]
FailureReason = Result | Literal["prompt_too_long"]

RETRY_ONCE: set[Result] = {"invalid_output", "rate_limited", "unavailable"}
RETRY_DELAY_SECONDS = 1.0

# Tokens the provider adds around each message, and room to explain an invalid answer.
MESSAGE_TOKENS = 10
CORRECTION_TOKENS = 400
MAX_PROBLEM_CHARACTERS = 300


class ModelCallFailed(Exception):
    """No usable answer, after any retry. The caller must escalate."""

    def __init__(self, reason: FailureReason) -> None:
        super().__init__(reason)
        self.reason = reason


class StructuredOutput(BaseModel):
    """Base for structured answers. OpenAI needs every field to be required, so no defaults."""

    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class CallContext:
    """Who a call is for. The tenant comes from the authenticated context.

    The conversation must already be committed, because usage rows refer to it.
    """

    tenant_id: UUID
    step: str
    conversation_id: UUID | None = None
    prompt_version: str | None = None


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class PromptChunk:
    id: UUID
    text: str


@dataclass(frozen=True)
class Prompt:
    instructions: str
    messages: Sequence[Message]
    # Best first. The last ones are dropped if the prompt is too long. The rest go in one
    # message, just before the last of the messages above.
    chunks: Sequence[PromptChunk] = ()


@dataclass(frozen=True)
class Reply[T]:
    value: T
    chunk_ids: list[UUID]
    dropped_chunk_ids: list[UUID]


@dataclass(frozen=True)
class Embeddings:
    model: str
    vectors: list[list[float]]


@dataclass(frozen=True)
class _Answer[T]:
    value: T
    input_tokens: int
    output_tokens: int


class _AttemptFailed(Exception):
    def __init__(
        self, result: Result, input_tokens: int = 0, output_tokens: int = 0, problem: str = ""
    ) -> None:
        super().__init__(result)
        self.result: Result = result
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.problem = problem


class _InvalidOutput(Exception):
    """The message says what was wrong, for the model's second attempt."""


def build_provider(settings: Settings) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value(),
        timeout=settings.llm_timeout_seconds,
        # Its hidden retries would not get a usage row.
        max_retries=0,
    )


class ModelClient:
    def __init__(self, settings: Settings, provider: AsyncOpenAI, record: RecordUsage) -> None:
        self._settings = settings
        self._provider = provider
        self._record = record

    async def chat(self, context: CallContext, role: Role, prompt: Prompt) -> Reply[str]:
        def parse(text: str) -> str:
            if not text.strip():
                raise _InvalidOutput("it was empty")
            return text

        return await self._respond(context, role, prompt, parse, schema=None)

    async def structured[T: StructuredOutput](
        self, context: CallContext, role: Role, prompt: Prompt, output_type: type[T]
    ) -> Reply[T]:
        def parse(text: str) -> T:
            try:
                return output_type.model_validate_json(text)
            except ValidationError as error:
                problems = error.errors(include_input=False, include_url=False)
                raise _InvalidOutput(
                    "; ".join(f"{'.'.join(map(str, p['loc']))}: {p['msg']}" for p in problems)
                ) from None

        schema = {
            "type": "json_schema",
            "name": output_type.__name__,
            "schema": output_type.model_json_schema(),
            "strict": True,
        }
        return await self._respond(context, role, prompt, parse, schema)

    async def embed(self, context: CallContext, texts: Sequence[str]) -> Embeddings:
        settings = self._settings
        # Ollama cuts longer text without saying so, and the client cannot turn that off.
        if any(estimate_tokens(text) > settings.llm_context_tokens for text in texts):
            raise ModelCallFailed("prompt_too_long")

        async def send(_: str) -> _Answer[list[list[float]]]:
            response = await self._provider.embeddings.create(
                model=settings.embedding_model,
                input=list(texts),
                dimensions=settings.embedding_dimensions,
            )
            input_tokens = response.usage.prompt_tokens if response.usage else 0
            vectors = [item.embedding for item in sorted(response.data, key=lambda d: d.index)]
            if len(vectors) != len(texts) or any(
                len(vector) != settings.embedding_dimensions for vector in vectors
            ):
                raise _AttemptFailed("wrong_dimensions", input_tokens)
            return _Answer(vectors, input_tokens, 0)

        vectors = await self._call(context, settings.embedding_model, [], [], send)
        return Embeddings(settings.embedding_model, vectors)

    async def _respond[T](
        self,
        context: CallContext,
        role: Role,
        prompt: Prompt,
        parse: Callable[[str], T],
        schema: dict[str, Any] | None,
    ) -> Reply[T]:
        settings = self._settings
        if role == "router":
            model, effort = settings.router_model, settings.router_reasoning_effort
        else:
            model, effort = settings.reply_model, settings.reply_reasoning_effort

        chunks = self._chunks_that_fit(prompt, schema)
        chunk_ids = [chunk.id for chunk in chunks]
        dropped_ids = [chunk.id for chunk in prompt.chunks[len(chunks) :]]

        options: dict[str, Any] = {}
        if schema is not None:
            options["text"] = {"format": schema}
        if settings.llm_temperature is not None:
            options["temperature"] = settings.llm_temperature
        if effort is not None:
            options["reasoning"] = {"effort": effort}

        async def send(problem: str) -> _Answer[T]:
            messages = _with_chunks(prompt.messages, chunks)
            if problem:
                messages.append(
                    Message("user", f"Your last answer was not valid: {problem}. Answer again.")
                )
            response: Response = await self._provider.responses.create(
                model=model,
                instructions=prompt.instructions,
                input=[{"role": m.role, "content": m.content} for m in messages],
                max_output_tokens=settings.llm_max_output_tokens,
                # Refuse a prompt that is too long instead of cutting it.
                truncation="disabled",
                # OpenAI otherwise keeps the conversation for later retrieval.
                store=False,
                **options,
            )
            return _read(response, settings.llm_max_output_tokens, parse)

        value = await self._call(context, model, chunk_ids, dropped_ids, send)
        return Reply(value, chunk_ids, dropped_ids)

    def _chunks_that_fit(
        self, prompt: Prompt, schema: dict[str, Any] | None
    ) -> Sequence[PromptChunk]:
        limit = (
            self._settings.llm_context_tokens
            - self._settings.llm_max_output_tokens
            - CORRECTION_TOKENS
            - (estimate_tokens(json.dumps(schema)) if schema else 0)
            - estimate_tokens(prompt.instructions)
            - MESSAGE_TOKENS
        )
        for count in range(len(prompt.chunks), -1, -1):
            chunks = prompt.chunks[:count]
            # Without any of its chunks, an answer would have nothing to rely on.
            if prompt.chunks and not chunks:
                break
            messages = _with_chunks(prompt.messages, chunks)
            if sum(estimate_tokens(m.content) + MESSAGE_TOKENS for m in messages) <= limit:
                return chunks
        raise ModelCallFailed("prompt_too_long")

    async def _call[T](
        self,
        context: CallContext,
        model: str,
        chunk_ids: list[UUID],
        dropped_chunk_ids: list[UUID],
        send: Callable[[str], Awaitable[_Answer[T]]],
    ) -> T:
        """Make one attempt, or two if the first failure may pass. Record each of them."""

        async def record(result: Result, input_tokens: int, output_tokens: int) -> None:
            await self._record(
                Usage(
                    tenant_id=context.tenant_id,
                    conversation_id=context.conversation_id,
                    step=context.step,
                    model=model,
                    prompt_version=context.prompt_version,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    latency_ms=round((perf_counter() - started) * 1000),
                    chunk_ids=chunk_ids,
                    dropped_chunk_ids=dropped_chunk_ids,
                    result=result,
                )
            )

        problem = ""
        retried = False
        while True:
            started = perf_counter()
            try:
                async with asyncio.timeout(self._settings.llm_timeout_seconds):
                    answer = await send(problem)
            except Exception as error:
                failure = _to_failure(error)
            else:
                await record("ok", answer.input_tokens, answer.output_tokens)
                return answer.value

            await record(failure.result, failure.input_tokens, failure.output_tokens)
            if retried or failure.result not in RETRY_ONCE:
                raise ModelCallFailed(failure.result)
            retried = True
            problem = failure.problem
            if failure.result != "invalid_output":
                await asyncio.sleep(RETRY_DELAY_SECONDS)


def _with_chunks(messages: Sequence[Message], chunks: Sequence[PromptChunk]) -> list[Message]:
    if not chunks:
        return list(messages)
    context = Message("user", "\n\n".join(chunk.text for chunk in chunks))
    return [*messages[:-1], context, *messages[-1:]]


def _read[T](response: Response, max_output_tokens: int, parse: Callable[[str], T]) -> _Answer[T]:
    used_input = response.usage.input_tokens if response.usage else 0
    used_output = response.usage.output_tokens if response.usage else 0

    def failed(result: Result, problem: str = "") -> _AttemptFailed:
        return _AttemptFailed(result, used_input, used_output, problem)

    if response.status == "failed":
        raise failed("provider_error")
    reason = response.incomplete_details.reason if response.incomplete_details else None
    if reason == "content_filter" or any(
        part.type == "refusal"
        for item in response.output
        if item.type == "message"
        for part in item.content
    ):
        raise failed("refused")
    # Ollama says "completed" even when the reply hit the limit, so the count decides.
    if response.status != "completed" or used_output >= max_output_tokens:
        raise failed("cut_off")
    try:
        return _Answer(parse(response.output_text), used_input, used_output)
    except _InvalidOutput as error:
        raise failed("invalid_output", str(error)[:MAX_PROBLEM_CHARACTERS]) from None


def _to_failure(error: Exception) -> _AttemptFailed:
    match error:
        case _AttemptFailed():
            return error
        case TimeoutError() | openai.APITimeoutError():
            result: Result = "timeout"
        case openai.RateLimitError():
            result = "rate_limited"
        case openai.APIConnectionError() | openai.InternalServerError():
            result = "unavailable"
        case _:
            result = "provider_error"
    # Never the error's text, which can repeat the prompt.
    logger.warning(
        "Model call failed: %s status=%s code=%s",
        type(error).__name__,
        getattr(error, "status_code", None),
        getattr(error, "code", None),
    )
    return _AttemptFailed(result)


@lru_cache
def get_model_client() -> ModelClient:
    settings = get_settings()
    return ModelClient(settings, build_provider(settings), usage_recorder(get_engine()))
