from __future__ import annotations

import json

import httpx
import numpy as np
import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.core.llm import LLMError, LLMService, ProviderNotConfigured


def _cfg(**patch) -> Config:
    raw = build_default_config()
    raw["providers"]["chat"].update({"base_url": "https://llm.test/v1", "api_key": "sk-test", "model": "chat-model"})
    raw["providers"]["embedding"].update({"base_url": "https://embed.test/v1", "api_key": "sk-embed", "model": "embed-model", "dimensions": 3})
    raw["providers"]["vision"].update({"base_url": "https://vision.test/v1", "api_key": "sk-v", "model": "vl-model"})
    raw["providers"]["audio"].update({"base_url": "https://audio.test/v1", "api_key": "sk-a", "model": "omni-model", "format": "mp4"})
    for key, value in patch.items():
        raw[key] = value
    return Config(raw)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_chat_posts_openai_payload_and_parses_content() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": [{"type": "text", "text": "[欣喜]你好呀"}]}}
                ]
            },
        )

    service = LLMService(_cfg(), client=_client(handler))
    result = await service.chat([{"role": "user", "content": "hi"}], json_mode=True, extra_body={"x": 1})
    assert result == "[欣喜]你好呀"
    request = captured[0]
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "chat-model"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["response_format"] == {"type": "json_object"}
    assert body["x"] == 1
    assert body["temperature"] == 0.5
    await service.close()


@pytest.mark.asyncio
async def test_chat_requires_base_url_model_and_key_where_applicable() -> None:
    raw = build_default_config()
    raw["providers"]["embedding"]["api_key"] = ""
    raw["providers"]["chat"]["api_key"] = ""
    service = LLMService(Config(raw), client=_client(lambda r: httpx.Response(500)))
    with pytest.raises(ProviderNotConfigured):
        await service.embed(["hello"])
    assert not service.is_configured("embedding")
    # chat 允许无 key 的本地 OpenAI 兼容服务
    assert service.is_configured("chat", require_key=False)


@pytest.mark.asyncio
async def test_chat_stream_yields_deltas_and_checks_finish() -> None:
    captured: list[httpx.Request] = []
    sse = (
        'data: {"choices":[{"delta":{"content":"[欣喜]你"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"好"},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    service = LLMService(_cfg(), client=_client(handler))
    chunks = [chunk async for chunk in service.chat_stream([{"role": "user", "content": "hi"}])]
    assert chunks == ["[欣喜]你", "好"]
    body = json.loads(captured[0].content)
    assert body["stream"] is True
    assert "stream_options" not in body
    await service.close()


@pytest.mark.asyncio
async def test_chat_stream_rejects_empty_truncated_and_http_error() -> None:
    def empty_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="data: [DONE]\n\n", headers={"content-type": "text/event-stream"})

    service = LLMService(_cfg(), client=_client(empty_handler))
    with pytest.raises(LLMError, match="未返回正文"):
        _ = [chunk async for chunk in service.chat_stream([{"role": "user", "content": "hi"}])]

    def truncated_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"half"}}]}\n\n',
            headers={"content-type": "text/event-stream"},
        )

    service = LLMService(_cfg(), client=_client(truncated_handler))
    got: list[str] = []
    with pytest.raises(LLMError, match="意外中断"):
        async for chunk in service.chat_stream([{"role": "user", "content": "hi"}]):
            got.append(chunk)
    assert got == ["half"]

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key", headers={"content-type": "text/event-stream"})

    service = LLMService(_cfg(), client=_client(error_handler))
    with pytest.raises(LLMError, match="HTTP 401"):
        _ = [chunk async for chunk in service.chat_stream([{"role": "user", "content": "hi"}])]


@pytest.mark.asyncio
async def test_chat_retries_429_then_succeeds() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    service = LLMService(_cfg(), client=_client(handler), retry_delay_seconds=0.0)
    assert await service.chat([{"role": "user", "content": "hi"}]) == "ok"
    assert calls["n"] == 2
    await service.close()


@pytest.mark.asyncio
async def test_embeddings_normalize_and_validate() -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 2.0, 0.0]},
                    {"index": 0, "embedding": [3.0, 4.0, 0.0]},
                ]
            },
        )

    service = LLMService(_cfg(), client=_client(handler))
    vectors = await service.embed(["a", "b"])
    assert np.allclose(vectors[0], [0.6, 0.8, 0.0])
    assert np.allclose(vectors[1], [0.0, 1.0, 0.0])
    assert captured[0]["dimensions"] == 3
    await service.close()


@pytest.mark.asyncio
async def test_embeddings_reject_wrong_count_dimension_and_zero_vector() -> None:
    def wrong_count(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0, 0]}]})

    service = LLMService(_cfg(), client=_client(wrong_count))
    with pytest.raises(LLMError, match="数量不符"):
        await service.embed(["a", "b"])

    def wrong_dim(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0]}]})

    service = LLMService(_cfg(), client=_client(wrong_dim))
    with pytest.raises(LLMError, match="维度不符"):
        await service.embed(["a"])

    def zero(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0, 0, 0]}]})

    service = LLMService(_cfg(), client=_client(zero))
    with pytest.raises(LLMError, match="零向量"):
        await service.embed(["a"])


@pytest.mark.asyncio
async def test_vision_and_audio_payload_shapes() -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "描述"}}]})

    service = LLMService(_cfg(), client=_client(handler))
    assert await service.describe_image("看图", "data:image/png;base64,AAAA") == "描述"
    content = captured[0]["messages"][0]["content"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == "data:image/png;base64,AAAA"
    assert await service.understand_audio("听音", "data:audio/wav;base64,BBBB") == "描述"
    audio_content = captured[1]["messages"][0]["content"]
    assert audio_content[1] == {
        "type": "input_audio",
        "input_audio": {"data": "data:audio/wav;base64,BBBB", "format": "mp4"},
    }
    await service.close()

