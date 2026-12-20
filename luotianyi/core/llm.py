from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import numpy as np

from ..config import Config, ConfigError

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """外部模型调用失败；消息不包含密钥或完整用户正文。"""


class ProviderNotConfigured(LLMError):
    pass


def _base_url(value: str) -> str:
    return value.strip().rstrip("/")


def _short(text: str, limit: int = 300) -> str:
    clean = " ".join(str(text).split())
    return clean[:limit]


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in {"text", "output_text"}:
                parts.append(str(part.get("text", "")))
        return "".join(parts)
    return ""


def _normalize_vector(vector: Sequence[Any]) -> list[float]:
    values = [float(item) for item in vector]
    if not values:
        raise LLMError("embedding 返回空向量")
    array = np.asarray(values, dtype=np.float64)
    if not np.all(np.isfinite(array)):
        raise LLMError("embedding 含非有限数值")
    norm = float(np.linalg.norm(array))
    if norm <= 0.0:
        raise LLMError("embedding 零向量")
    return (array / norm).astype(np.float32).tolist()


class LLMService:
    """OpenAI 兼容模型客户端：chat（流式/非流式）、embeddings、vision、audio。"""

    def __init__(
        self,
        config: Config,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        retry_delay_seconds: float = 0.25,
    ) -> None:
        self._config = config
        self._retry_delay = retry_delay_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(transport=transport, follow_redirects=True)

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def provider(self, name: str) -> dict[str, Any]:
        return self._config.provider(name)

    def is_configured(self, name: str, *, require_key: bool = True) -> bool:
        try:
            provider = self.provider(name)
        except ConfigError:
            return False
        base_url = str(provider.get("base_url") or "").strip()
        model = str(provider.get("model") or "").strip()
        if not base_url or not model:
            return False
        if require_key and not str(provider.get("api_key") or "").strip():
            return False
        return True

    def _headers(self, provider: dict[str, Any]) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        api_key = str(provider.get("api_key") or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _require(self, name: str, *, require_key: bool = True) -> dict[str, Any]:
        provider = self.provider(name)
        if not self.is_configured(name, require_key=require_key):
            missing = "API Key" if not str(provider.get("api_key") or "").strip() else "Base URL 或模型名"
            raise ProviderNotConfigured(f"模型 {name} 未配置：缺少 {missing}")
        return provider

    def _endpoint(self, provider: dict[str, Any], path: str) -> str:
        base = _base_url(str(provider.get("base_url") or ""))
        if base.endswith("/chat/completions") or base.endswith("/embeddings"):
            return base
        return f"{base}/{path.lstrip('/')}"

    def _build_chat_payload(
        self,
        provider: dict[str, Any],
        messages: list[dict[str, Any]],
        *,
        temperature: float | None,
        top_p: float | None,
        max_tokens: int | None,
        json_mode: bool,
        stream: bool,
        extra_body: dict[str, Any] | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": provider.get("model"),
            "messages": messages,
        }
        params = {
            "temperature": temperature if temperature is not None else provider.get("temperature"),
            "top_p": top_p if top_p is not None else provider.get("top_p"),
            "max_tokens": max_tokens if max_tokens is not None else provider.get("max_tokens"),
        }
        payload.update({key: value for key, value in params.items() if value is not None})
        if provider.get("enable_thinking") is True:
            payload["enable_thinking"] = True
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if stream:
            payload["stream"] = True
            if provider.get("stream_options"):
                payload["stream_options"] = {"include_usage": True}
        for source in (provider.get("extra_body"), extra_body):
            if isinstance(source, dict):
                payload.update(source)
        if stream:
            payload["stream"] = True
        return payload

    async def _post_json(
        self,
        provider_name: str,
        provider: dict[str, Any],
        url: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
        retries: int = 1,
    ) -> dict[str, Any]:
        timeout_value = float(timeout or provider.get("timeout_seconds") or 120)
        headers = self._headers(provider)
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                response = await self._client.post(url, json=payload, headers=headers, timeout=timeout_value)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < retries:
                    await asyncio.sleep(self._retry_delay * (attempt + 1))
                    continue
                raise LLMError(f"模型 {provider_name} 网络失败或超时：{type(exc).__name__}") from exc
            if response.status_code >= 400:
                body = _short(response.text)
                if response.status_code in {408, 409, 429, 500, 502, 503, 504} and attempt < retries:
                    await asyncio.sleep(self._retry_delay * (attempt + 1))
                    continue
                raise LLMError(f"模型 {provider_name} 返回 HTTP {response.status_code}：{body}")
            try:
                data = response.json()
            except ValueError as exc:
                raise LLMError(f"模型 {provider_name} 返回了非 JSON 响应") from exc
            if not isinstance(data, dict):
                raise LLMError(f"模型 {provider_name} 响应格式非法")
            if isinstance(data.get("error"), dict):
                message = _short(str(data["error"].get("message") or data["error"]))
                raise LLMError(f"模型 {provider_name} 返回错误：{message}")
            return data
        raise LLMError(f"模型 {provider_name} 调用失败：{type(last_error).__name__ if last_error else 'unknown'}")

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        provider: str = "chat",
        temperature: float | None = None,
        top_p: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        extra_body: dict[str, Any] | None = None,
        timeout: float | None = None,
        retries: int = 1,
    ) -> str:
        cfg = self._require(provider, require_key=False) if provider in {"chat", "assist", "vision"} else self._require(provider)
        url = self._endpoint(cfg, "chat/completions")
        payload = self._build_chat_payload(
            cfg,
            messages,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            json_mode=json_mode,
            stream=False,
            extra_body=extra_body,
        )
        data = await self._post_json(provider, cfg, url, payload, timeout=timeout, retries=retries)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError(f"模型 {provider} 响应缺少 choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = _content_text(message.get("content") if isinstance(message, dict) else None)
        if not content.strip():
            raise LLMError(f"模型 {provider} 返回空内容")
        return content

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        provider: str = "chat",
        temperature: float | None = None,
        top_p: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        extra_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> AsyncIterator[str]:
        cfg = self._require(provider, require_key=False)
        url = self._endpoint(cfg, "chat/completions")
        payload = self._build_chat_payload(
            cfg,
            messages,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            json_mode=json_mode,
            stream=True,
            extra_body=extra_body,
        )
        timeout_value = float(timeout or cfg.get("timeout_seconds") or 120)
        headers = self._headers(cfg)
        headers["Accept"] = "text/event-stream"
        yielded = False
        finish_reason: str | None = None
        saw_done = False
        try:
            async with self._client.stream(
                "POST", url, json=payload, headers=headers, timeout=timeout_value
            ) as response:
                if response.status_code >= 400:
                    body = _short((await response.aread()).decode("utf-8", "replace"))
                    raise LLMError(f"模型 {provider} 返回 HTTP {response.status_code}：{body}")
                async for raw_line in response.aiter_lines():
                    line = raw_line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_text = line[5:].strip()
                    if data_text == "[DONE]":
                        saw_done = True
                        break
                    try:
                        chunk = json.loads(data_text)
                    except json.JSONDecodeError as exc:
                        raise LLMError(f"模型 {provider} 流式响应包含非法 JSON") from exc
                    if isinstance(chunk, dict) and chunk.get("error"):
                        error = chunk["error"]
                        message = _short(str(error.get("message") if isinstance(error, dict) else error))
                        raise LLMError(f"模型 {provider} 流式错误：{message}")
                    choices = chunk.get("choices") if isinstance(chunk, dict) else None
                    if not isinstance(choices, list) or not choices:
                        continue
                    choice = choices[0] if isinstance(choices[0], dict) else {}
                    delta = choice.get("delta") or {}
                    content = _content_text(delta.get("content"))
                    if content:
                        yielded = True
                        yield content
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
        except httpx.TimeoutException as exc:
            raise LLMError(f"模型 {provider} 流式请求超时") from exc
        except httpx.TransportError as exc:
            raise LLMError(f"模型 {provider} 流式连接中断") from exc
        if not yielded:
            raise LLMError(f"模型 {provider} 流式响应未返回正文")
        if finish_reason is not None and finish_reason not in {"stop", "length"}:
            raise LLMError(f"模型 {provider} 流式响应异常结束：{finish_reason}")
        if finish_reason is None and not saw_done:
            raise LLMError(f"模型 {provider} 流式响应意外中断")

    async def embed(
        self,
        texts: Sequence[str],
        *,
        provider: str = "embedding",
        timeout: float | None = None,
        retries: int = 1,
    ) -> list[list[float]]:
        cfg = self._require(provider)
        items = [str(text) for text in texts]
        if not items:
            return []
        url = self._endpoint(cfg, "embeddings")
        payload: dict[str, Any] = {"model": cfg.get("model"), "input": items}
        if cfg.get("dimensions"):
            payload["dimensions"] = int(cfg["dimensions"])
        for key, value in (cfg.get("extra_body") or {}).items():
            payload.setdefault(key, value)
        data = await self._post_json(
            provider,
            cfg,
            url,
            payload,
            timeout=timeout or cfg.get("timeout_seconds"),
            retries=retries,
        )
        rows = data.get("data")
        if not isinstance(rows, list) or len(rows) != len(items):
            raise LLMError(f"embedding 返回数量不符：期望 {len(items)}")
        indexed: dict[int, list[float]] = {}
        expected_dim = cfg.get("dimensions")
        for fallback_index, row in enumerate(rows):
            if not isinstance(row, dict) or not isinstance(row.get("embedding"), list):
                raise LLMError("embedding 响应格式非法")
            index = row.get("index", fallback_index)
            if not isinstance(index, int) or index < 0 or index >= len(items) or index in indexed:
                raise LLMError("embedding 响应 index 非法或重复")
            vector = row["embedding"]
            if expected_dim and len(vector) != int(expected_dim):
                raise LLMError(f"embedding 维度不符：期望 {expected_dim}，实际 {len(vector)}")
            indexed[index] = _normalize_vector(vector)
        if len(indexed) != len(items):
            raise LLMError("embedding 响应缺少部分条目")
        return [indexed[index] for index in range(len(items))]

    async def describe_image(self, prompt: str, image_data_url: str, *, timeout: float | None = None) -> str:
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_data_url, "detail": "auto"}},
                ],
            }
        ]
        return await self.chat(messages, provider="vision", timeout=timeout, retries=1)

    async def understand_audio(
        self,
        prompt: str,
        audio_data_uri: str,
        *,
        audio_format: str | None = None,
        timeout: float | None = None,
    ) -> str:
        cfg = self._require("audio")
        fmt = audio_format or str(cfg.get("format") or "mp4")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "input_audio", "input_audio": {"data": audio_data_uri, "format": fmt}},
                ],
            }
        ]
        return await self.chat(messages, provider="audio", timeout=timeout, retries=1)

    async def chat_json(
        self,
        messages: list[dict[str, Any]],
        *,
        provider: str = "assist",
        temperature: float | None = None,
        max_tokens: int | None = None,
        retries: int = 1,
        timeout: float | None = None,
    ) -> str:
        return await self.chat(
            messages,
            provider=provider,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
            retries=retries,
            timeout=timeout,
        )

