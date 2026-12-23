from __future__ import annotations

import asyncio
import io
import json
import shutil
import sys
import wave
from collections import deque
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agentluo_lite.runtime.core import Core  # noqa: E402
from agentluo_lite.infrastructure.platform.paths import InstallPaths  # noqa: E402


def wav_bytes(ms: int = 120, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * int(rate * ms / 1000))
    return buffer.getvalue()


class FakeBackend:
    """MockTransport 驱动的模型/TTS 服务替身。"""

    def __init__(self) -> None:
        self.chat_responses: deque[Any] = deque()
        self.function_responses: deque[Any] = deque()
        self.image_responses: deque[Any] = deque()
        self.embed_vectors: dict[str, list[float]] = {}
        self.requests: list[dict[str, Any]] = []
        self.tts_audio: bytes = wav_bytes(200)
        self.fail_embed = False
        self.fail_rerank = False
        self.embed_dim = 4
        self.rerank_results: deque[Any] = deque()
        self.tts_url = "https://93.184.216.34/audio.wav"
        self.get_requests: list[str] = []

    def _next(self, queue: deque, default: str) -> str:
        if not queue:
            return default
        item = queue.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET":
            self.get_requests.append(url)
            path = request.url.path
            if path == "/audio.wav":
                return httpx.Response(200, content=self.tts_audio, headers={"content-type": "audio/wav"})
            if path == "/redirect-audio":
                return httpx.Response(302, headers={"location": "https://93.184.216.34/audio.wav"})
            if path == "/redirect-to-metadata":
                return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
            return httpx.Response(404)
        body = {}
        if request.content:
            try:
                body = json.loads(request.content)
            except ValueError:
                body = {}
        self.requests.append({"method": request.method, "url": url, "body": body, "headers": dict(request.headers)})
        path = request.url.path
        if path.endswith("/chat/completions"):
            if body.get("stream"):
                raw = self._next(self.chat_responses, "[中性]这是默认回复。")
                if isinstance(raw, Exception):
                    raise raw
                chunks = raw if isinstance(raw, list) else [str(raw)]
                lines = []
                for chunk in chunks:
                    lines.append("data: " + json.dumps({"choices": [{"delta": {"content": chunk}, "finish_reason": None}]}, ensure_ascii=False))
                    lines.append("")
                lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}))
                lines.append("")
                lines.append("data: [DONE]")
                lines.append("")
                return httpx.Response(200, text="\n".join(lines), headers={"content-type": "text/event-stream"})
            raw = self._next(self.function_responses, "OK")
            if isinstance(raw, Exception):
                raise raw
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": str(raw)}}]})
        if path.endswith("/embeddings"):
            if self.fail_embed:
                return httpx.Response(500, json={"error": {"message": "embed failed"}})
            inputs = body.get("input") or []
            if isinstance(inputs, str):
                inputs = [inputs]
            dim = int(body.get("dimensions") or self.embed_dim)
            data = []
            for i, text in enumerate(inputs):
                vec = self.embed_vectors.get(str(text))
                if vec is None:
                    # 基于文本哈希的确定性向量
                    import hashlib

                    digest = hashlib.sha256(str(text).encode("utf-8")).digest()
                    vec = [1.0 + (digest[j] % 17) / 10.0 for j in range(dim)]
                data.append({"index": i, "embedding": vec[:dim]})
            return httpx.Response(200, json={"data": data})
        if "rerank" in path:
            if self.fail_rerank:
                return httpx.Response(500, json={"error": {"message": "rerank failed"}})
            docs = ((body.get("input") or {}).get("documents")) or []
            if self.rerank_results:
                results = self.rerank_results.popleft()
            else:
                results = [{"index": i, "relevance_score": 1.0 - i * 0.01} for i in range(len(docs))]
            return httpx.Response(200, json={"output": {"results": results}})
        if "SpeechSynthesizer" in path:
            return httpx.Response(200, json={"output": {"finish_reason": "stop", "audio": {"url": self.tts_url, "duration": 0.2}}})
        return httpx.Response(404, json={"error": {"message": f"unexpected {path}"}})


@pytest.fixture(scope="session")
def resources_template(tmp_path_factory) -> Path:
    target = tmp_path_factory.mktemp("resources") / "resources"
    # 测试用资源模板不复制体积较大的歌曲包；点歌测试自行生成最小夹具，真实歌曲包另行核验
    shutil.copytree(ROOT / "resources", target, ignore=shutil.ignore_patterns("song_pack"))
    return target


@pytest.fixture()
def install_root(tmp_path: Path, resources_template: Path) -> Path:
    root = tmp_path / "install"
    root.mkdir()
    shutil.copytree(resources_template, root / "resources")
    return root


@pytest.fixture()
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture()
def paths(install_root: Path) -> InstallPaths:
    return InstallPaths(install_root)


def make_core(paths: InstallPaths, backend: FakeBackend, **kwargs: Any) -> Core:
    transport = httpx.MockTransport(backend.handler)
    return Core(paths, transport=transport, **kwargs)


async def configure_one_key(core: Core, *, workspace_id: str = "ws-test", embed_dim: int = 4) -> None:
    await core.save_one_key("sk-test-key", workspace_id)
    # 缩小 embedding 维度，便于测试；同时验证保存与验证分离
    await core.save_manual_model("embedding", base_url=core.config.model_cfg("embedding")["base_url"], model=core.config.model_cfg("embedding")["model"], extra={"dimensions": embed_dim})
    await core.save_manual_model("tts", base_url=core.config.model_cfg("tts")["base_url"], model="qwen-audio-3.1-tts-next", extra={"format": "wav", "sample_rate": 48000, "channels": 1})


async def wait_until(predicate, timeout: float = 8.0, interval: float = 0.02):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        result = predicate()
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            return result
        await asyncio.sleep(interval)
    raise AssertionError("wait_until 超时")


class AutoPlayback:
    """监听核心事件：收到 play 后按指定状态回应 playback_ended。"""

    def __init__(self, core: Core, status: str = "completed") -> None:
        self.core = core
        self.status = status
        self.plays: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        core.events.subscribe(self._on_event)

    async def _on_event(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if event.get("type") == "play":
            self.plays.append(event)
            status = self.status
            if callable(self.status):
                status = self.status(event)
                if asyncio.iscoroutine(status):
                    status = await status
            if status is not None:
                asyncio.get_running_loop().create_task(self.core.playback_ended(event["play_id"], status))
