"""The real model client with scripted replies, so tests also run its checks.

Give FakeModels one reply per expected call. It never opens a connection.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2
from openai import AsyncOpenAI
from pydantic import SecretStr

from app.config import Settings
from app.db.models import Usage
from app.llm.client import ModelClient
from app.llm.usage import RecordUsage

type FakeReply = Callable[[httpx2.Request], httpx2.Response]


def fake_settings(**changes: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": SecretStr("unused"),
        "app_env": "local",
        "llm_base_url": "http://models.invalid/v1",
        "llm_api_key": SecretStr("fake-key"),
        "router_model": "fake-router",
        "reply_model": "fake-reply",
        "embedding_model": "fake-embedding",
    }
    return Settings.model_construct(**(values | changes))


def says(
    text: str,
    *,
    status: str = "completed",
    incomplete_reason: str | None = None,
    input_tokens: int = 100,
    output_tokens: int = 10,
) -> FakeReply:
    return _response(
        [{"type": "output_text", "text": text, "annotations": []}],
        status,
        incomplete_reason,
        input_tokens,
        output_tokens,
    )


def refuses() -> FakeReply:
    return _response([{"type": "refusal", "refusal": "No."}], "completed", None, 100, 10)


def _response(
    content: list[dict[str, Any]],
    status: str,
    incomplete_reason: str | None,
    input_tokens: int,
    output_tokens: int,
) -> FakeReply:
    body = {
        "id": "resp_fake",
        "object": "response",
        "created_at": 0,
        "model": "fake",
        "status": status,
        "incomplete_details": {"reason": incomplete_reason} if incomplete_reason else None,
        "output": [
            {
                "id": "msg_fake",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": content,
            }
        ],
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    }
    return lambda _: httpx2.Response(200, json=body)


def embeds(*vectors: list[float], input_tokens: int = 100) -> FakeReply:
    # Last first, because the client must go by index.
    data = [
        {"object": "embedding", "index": index, "embedding": vector}
        for index, vector in enumerate(vectors)
    ]
    body = {
        "object": "list",
        "model": "fake",
        "data": data[::-1],
        "usage": {"prompt_tokens": input_tokens, "total_tokens": input_tokens},
    }
    return lambda _: httpx2.Response(200, json=body)


def fails(status_code: int, message: str = "failed") -> FakeReply:
    return lambda _: httpx2.Response(status_code, json={"error": {"message": message}})


def times_out(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("too slow", request=request)


def disconnects(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


class FakeModels:
    """Use .client in place of the real one, then check .requests and .usage."""

    def __init__(
        self, *replies: FakeReply, record: RecordUsage | None = None, **settings: Any
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.usage: list[Usage] = []
        self._replies = list(replies)
        chosen = fake_settings(**settings)
        provider = AsyncOpenAI(
            base_url=chosen.llm_base_url,
            api_key=chosen.llm_api_key.get_secret_value(),
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self._answer)),
        )
        self.client = ModelClient(chosen, provider, record or self._keep)

    @property
    def results(self) -> list[str]:
        return [row.result for row in self.usage]

    async def _keep(self, usage: Usage) -> None:
        self.usage.append(usage)

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        assert self._replies, "The code made more model calls than the test expected"
        return self._replies.pop(0)(request)
