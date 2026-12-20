from __future__ import annotations

from typing import Any


class ScriptedLLM:
    """测试用 LLM 替身：按调用顺序返回预设响应并记录请求。"""

    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []
        self.configured = {"chat": True, "assist": True, "embedding": False, "vision": True, "audio": True}
        self.embed_vector = [1.0, 0.0, 0.0, 0.0]
        self.fail_next: Exception | None = None

    def is_configured(self, name: str, *, require_key: bool = True) -> bool:
        return bool(self.configured.get(name, False))

    def provider(self, name: str) -> dict[str, Any]:
        return {"model": f"{name}-model", "base_url": "https://fake.test/v1", "api_key": "x"}

    async def chat(self, messages, *, provider="chat", **kwargs):
        self.calls.append({"kind": "chat", "provider": provider, "messages": messages, **kwargs})
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc
        if not self.responses:
            raise RuntimeError("no scripted response")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def chat_stream(self, messages, *, provider="chat", **kwargs):
        self.calls.append({"kind": "stream", "provider": provider, "messages": messages, **kwargs})
        if not self.responses:
            raise RuntimeError("no scripted stream")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            item = [item]
        for piece in item:
            yield piece

    async def embed(self, texts, **kwargs):
        self.calls.append({"kind": "embed", "texts": list(texts)})
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc
        return [list(self.embed_vector) for _ in texts]

    async def describe_image(self, prompt, data_url, **kwargs):
        self.calls.append({"kind": "vision", "prompt": prompt, "data_url": data_url})
        if not self.responses:
            return "一张测试图片。"
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def understand_audio(self, prompt, data_uri, **kwargs):
        self.calls.append({"kind": "audio", "prompt": prompt, "data_uri": data_uri})
        if not self.responses:
            raise RuntimeError("no scripted audio")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        return None


class ScriptedTTS:
    def __init__(self, configured: bool = True, fail: bool = False) -> None:
        self.configured = configured
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return self.configured

    async def synthesize(self, text, tone="normal"):
        from luotianyi.tts import AudioBlob, TTSError, TTSSynthesis
        from pathlib import Path

        self.calls.append((text, tone))
        if self.fail:
            raise TTSError("tts down")
        from tests.test_reply_and_tts import WAV

        return TTSSynthesis(AudioBlob(WAV, "wav", "audio/wav"), Path(f"fake-{len(self.calls)}.wav"), cached=False)

    async def close(self) -> None:
        return None

