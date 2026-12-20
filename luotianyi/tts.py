from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx

from .config import Config

log = logging.getLogger(__name__)


class TTSError(RuntimeError):
    pass


class TTSNotConfigured(TTSError):
    pass


@dataclass(frozen=True)
class AudioBlob:
    data: bytes
    fmt: str  # wav | mp3 | ...
    mime: str


@dataclass(frozen=True)
class TTSSynthesis:
    audio: AudioBlob
    cache_path: Path
    cached: bool = False


def sniff_audio(data: bytes, content_type: str | None = None) -> tuple[str, str]:
    ctype = (content_type or "").lower()
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav", "audio/wav"
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mp3", "audio/mpeg"
    if data[:4] == b"OggS":
        return "ogg", "audio/ogg"
    if data[:4] == b"fLaC":
        return "flac", "audio/flac"
    if data[4:8] == b"ftyp":
        return "m4a", "audio/mp4"
    if "mpeg" in ctype or "mp3" in ctype:
        return "mp3", "audio/mpeg"
    if "wav" in ctype or "x-wav" in ctype or "wave" in ctype:
        return "wav", "audio/wav"
    if "ogg" in ctype:
        return "ogg", "audio/ogg"
    if "flac" in ctype:
        return "flac", "audio/flac"
    if "mp4" in ctype or "m4a" in ctype or "aac" in ctype:
        return "m4a", "audio/mp4"
    if "json" in ctype or "text/" in ctype:
        raise TTSError("TTS 服务返回了非音频响应")
    return "wav", "audio/wav"


def _error_from_response(response: httpx.Response, body: bytes, provider: str) -> TTSError:
    text = body[:400].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            message = data.get("message") or data.get("error") or data.get("detail") or data.get("Msg")
            if isinstance(message, dict):
                message = message.get("message")
            if message:
                text = str(message)[:300]
    except ValueError:
        pass
    return TTSError(f"TTS({provider}) 返回 HTTP {response.status_code}：{text}")


class TTSProvider(Protocol):
    name: str

    async def synthesize(self, text: str, tone: str) -> AudioBlob: ...


class OpenAITTSProvider:
    name = "openai"

    def __init__(self, cfg: dict[str, Any], client: httpx.AsyncClient) -> None:
        self.cfg = cfg
        self.client = client

    def _configured(self) -> None:
        if not str(self.cfg.get("base_url") or "").strip() or not str(self.cfg.get("model") or "").strip():
            raise TTSNotConfigured("TTS(openai) 未配置：需要 base_url 与 model")

    def _url(self) -> str:
        base = str(self.cfg.get("base_url") or "").strip().rstrip("/")
        if base.endswith("/audio/speech"):
            return base
        return f"{base}/audio/speech"

    async def synthesize(self, text: str, tone: str) -> AudioBlob:
        self._configured()
        voices = self.cfg.get("tone_voices") or {}
        voice = voices.get(tone) or self.cfg.get("voice") or "alloy"
        response_format = str(self.cfg.get("response_format") or "mp3")
        payload: dict[str, Any] = {
            "model": self.cfg.get("model"),
            "input": text,
            "voice": voice,
            "response_format": response_format,
            "speed": float(self.cfg.get("speed") or 1.0),
        }
        extra = self.cfg.get("extra_body")
        if isinstance(extra, dict):
            payload.update(extra)
        headers = {"Content-Type": "application/json"}
        key = str(self.cfg.get("api_key") or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        timeout = float(self.cfg.get("timeout_seconds") or 60)
        try:
            response = await self.client.post(self._url(), json=payload, headers=headers, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise TTSError("TTS(openai) 请求超时") from exc
        except httpx.TransportError as exc:
            raise TTSError(f"TTS(openai) 网络错误：{type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise _error_from_response(response, response.content, self.name)
        data = response.content
        if not data:
            raise TTSError("TTS(openai) 返回空音频")
        fmt, mime = sniff_audio(data, response.headers.get("content-type"))
        return AudioBlob(data=data, fmt=fmt, mime=mime)

    def cache_identity(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "url": str(self.cfg.get("base_url") or ""),
            "model": self.cfg.get("model"),
            "voice": self.cfg.get("voice"),
            "format": self.cfg.get("response_format"),
            "speed": self.cfg.get("speed"),
            "tone_voices": self.cfg.get("tone_voices") or {},
            "extra": self.cfg.get("extra_body") or {},
        }


class GPTSoVITSProvider:
    name = "gpt_sovits"

    def __init__(self, cfg: dict[str, Any], client: httpx.AsyncClient) -> None:
        self.cfg = cfg
        self.client = client

    def _base(self) -> str:
        base = str(self.cfg.get("base_url") or "").strip().rstrip("/")
        if not base:
            raise TTSNotConfigured("TTS(gpt_sovits) 未配置：需要 base_url")
        return base

    def _tone_overrides(self, tone: str) -> dict[str, Any]:
        refs = self.cfg.get("tone_refs") or {}
        entry = refs.get(tone) if isinstance(refs, dict) else None
        if isinstance(entry, str):
            return {"ref_audio_path": entry}
        return dict(entry) if isinstance(entry, dict) else {}

    async def synthesize(self, text: str, tone: str) -> AudioBlob:
        version = str(self.cfg.get("api_version") or "v2")
        try:
            if version == "legacy":
                return await self._synthesize_legacy(text, tone)
            return await self._synthesize_v2(text, tone)
        except httpx.TimeoutException as exc:
            raise TTSError("TTS(gpt_sovits) 请求超时") from exc
        except httpx.TransportError as exc:
            raise TTSError(f"TTS(gpt_sovits) 网络错误：{type(exc).__name__}") from exc

    async def _synthesize_v2(self, text: str, tone: str) -> AudioBlob:
        cfg = self.cfg
        overrides = self._tone_overrides(tone)
        ref_audio = overrides.get("ref_audio_path", cfg.get("ref_audio_path")) or ""
        if overrides:
            ref_audio = overrides.get("ref_audio_path", ref_audio)
        if not str(ref_audio).strip():
            raise TTSNotConfigured("TTS(gpt_sovits) 未配置：需要 ref_audio_path（或当前语气的 tone_refs）")
        prompt_text = overrides.get("prompt_text", cfg.get("prompt_text", ""))
        payload: dict[str, Any] = {
            "text": text,
            "text_lang": overrides.get("text_lang", cfg.get("text_lang", "zh")),
            "ref_audio_path": ref_audio,
            "prompt_text": prompt_text,
            "prompt_lang": overrides.get("prompt_lang", cfg.get("prompt_lang", "zh")),
            "text_split_method": cfg.get("text_split_method", "cut5"),
            "media_type": cfg.get("media_type", "wav"),
            "streaming_mode": bool(cfg.get("streaming_mode", False)),
            "speed_factor": float(overrides.get("speed_factor", cfg.get("speed_factor", 1.0))),
            "top_k": int(cfg.get("top_k", 5)),
            "top_p": float(cfg.get("top_p", 1.0)),
            "temperature": float(cfg.get("temperature", 1.0)),
        }
        url = self._base() + "/tts"
        response = await self.client.post(url, json=payload, timeout=float(cfg.get("timeout_seconds") or 120))
        return self._parse_response(response)

    async def _synthesize_legacy(self, text: str, tone: str) -> AudioBlob:
        cfg = self.cfg
        legacy = cfg.get("legacy") or {}
        overrides = self._tone_overrides(tone)
        refer_wav = overrides.get("ref_audio_path", legacy.get("refer_wav_path") or cfg.get("ref_audio_path") or "")
        if not str(refer_wav).strip():
            raise TTSNotConfigured("TTS(gpt_sovits legacy) 未配置：需要 refer_wav_path")
        path = str(legacy.get("path") or "/api/tts")
        params: dict[str, Any] = {
            "text": text,
            "text_language": legacy.get("text_language", cfg.get("text_lang", "zh")),
            "refer_wav_path": refer_wav,
            "prompt_text": overrides.get("prompt_text", legacy.get("prompt_text", cfg.get("prompt_text", ""))),
            "prompt_language": overrides.get("prompt_lang", legacy.get("prompt_language", cfg.get("prompt_lang", "zh"))),
            "cut_punc": str(legacy.get("cut_punc") or ""),
        }
        url = self._base() + (path if path.startswith("/") else "/" + path)
        response = await self.client.get(url, params=params, timeout=float(cfg.get("timeout_seconds") or 120))
        return self._parse_response(response)

    def _parse_response(self, response: httpx.Response) -> AudioBlob:
        if response.status_code >= 400:
            raise _error_from_response(response, response.content, self.name)
        data = response.content
        if not data:
            raise TTSError("TTS(gpt_sovits) 返回空音频")
        fmt, mime = sniff_audio(data, response.headers.get("content-type"))
        return AudioBlob(data=data, fmt=fmt, mime=mime)

    def cache_identity(self) -> dict[str, Any]:
        cfg = dict(self.cfg)
        cfg.pop("api_key", None)
        return {"provider": self.name, **cfg}


class TTSService:
    """双后端 TTS：按配置选择 OpenAI 兼容或 GPT-SoVITS，带本地音频缓存。"""

    def __init__(
        self,
        config: Config,
        audio_dir: Path,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self.audio_dir = Path(audio_dir)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(transport=transport, follow_redirects=True)
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_size = 0

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def provider_name(self) -> str:
        return str(self._config.get("tts.provider") or "none")

    def provider(self) -> TTSProvider:
        tts = self._config.section("tts")
        name = str(tts.get("provider") or "none")
        if name == "openai":
            return OpenAITTSProvider(dict(tts.get("openai") or {}), self._client)
        if name == "gpt_sovits":
            return GPTSoVITSProvider(dict(tts.get("gpt_sovits") or {}), self._client)
        raise TTSNotConfigured("TTS 未启用：请在设置中选择 openai 或 gpt_sovits")

    def is_configured(self) -> bool:
        try:
            provider = self.provider()
            if isinstance(provider, OpenAITTSProvider):
                provider._configured()
                key = str(self._config.get("tts.openai.api_key") or "").strip()
                base = str(self._config.get("tts.openai.base_url") or "").lower()
                local = any(host in base for host in ("127.0.0.1", "localhost", "[::1]"))
                if not key and not local:
                    return False
            elif isinstance(provider, GPTSoVITSProvider):
                provider._base()
                if str(self._config.get("tts.gpt_sovits.api_version") or "v2") == "legacy":
                    legacy = self._config.get("tts.gpt_sovits.legacy") or {}
                    if not (legacy.get("refer_wav_path") or self._config.get("tts.gpt_sovits.ref_audio_path") or self._config.get("tts.gpt_sovits.tone_refs")):
                        return False
                elif not (self._config.get("tts.gpt_sovits.ref_audio_path") or self._config.get("tts.gpt_sovits.tone_refs")):
                    return False
            return True
        except TTSError:
            return False

    def _get_semaphore(self) -> asyncio.Semaphore:
        size = int(self._config.get("tts.concurrency") or 2)
        if self._semaphore is None or self._semaphore_size != size:
            self._semaphore = asyncio.Semaphore(max(1, size))
            self._semaphore_size = size
        return self._semaphore

    def _cache_key(self, provider: TTSProvider, text: str, tone: str) -> str:
        identity = getattr(provider, "cache_identity", lambda: {"provider": provider.name})()
        raw = json.dumps({"identity": identity, "text": text, "tone": tone}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]

    async def synthesize(self, text: str, tone: str = "normal") -> TTSSynthesis:
        clean = (text or "").strip()
        if not clean:
            raise TTSError("TTS 文本为空")
        provider = self.provider()
        key = self._cache_key(provider, clean, tone)
        cache_enabled = bool(self._config.get("tts.cache_enabled", True))
        if cache_enabled:
            for existing in sorted(self.audio_dir.glob(f"{key}.*")):
                if existing.suffix in {".wav", ".mp3", ".ogg", ".flac", ".m4a"} and existing.stat().st_size > 0:
                    data = existing.read_bytes()
                    fmt, mime = sniff_audio(data)
                    return TTSSynthesis(AudioBlob(data=data, fmt=fmt, mime=mime), existing, cached=True)
        async with self._get_semaphore():
            blob = await provider.synthesize(clean, tone)
        if not blob.data:
            raise TTSError("TTS 返回空音频")
        fmt = blob.fmt or "wav"
        path = self.audio_dir / f"{key}.{fmt}"
        self._write_atomic(path, blob.data)
        return TTSSynthesis(blob, path, cached=False)

    @staticmethod
    def _write_atomic(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tts-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def test_payload_shape(self, text: str, tone: str = "normal") -> dict[str, Any]:
        """供设置页/自检展示将要调用的后端与关键参数（不含密钥）。"""
        tts = self._config.section("tts")
        name = str(tts.get("provider") or "none")
        if name == "openai":
            cfg = dict(tts.get("openai") or {})
            return {
                "provider": "openai",
                "url": OpenAITTSProvider(cfg, self._client)._url(),
                "model": cfg.get("model"),
                "voice": (cfg.get("tone_voices") or {}).get(tone) or cfg.get("voice"),
                "response_format": cfg.get("response_format"),
                "text": text,
            }
        if name == "gpt_sovits":
            cfg = dict(tts.get("gpt_sovits") or {})
            return {
                "provider": "gpt_sovits",
                "api_version": cfg.get("api_version"),
                "url": str(cfg.get("base_url") or "").rstrip("/") + ("/tts" if cfg.get("api_version") != "legacy" else str((cfg.get("legacy") or {}).get("path") or "/api/tts")),
                "text_lang": cfg.get("text_lang"),
                "ref_audio_path": cfg.get("ref_audio_path"),
                "text": text,
            }
        return {"provider": "none"}

    def decode_file_base64(self, path: Path) -> str:
        data = Path(path).read_bytes()
        fmt, mime = sniff_audio(data)
        return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
