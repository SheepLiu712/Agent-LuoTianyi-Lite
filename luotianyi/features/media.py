from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from ..config import Config
from ..core.db import Database
from ..core.timeutil import now_iso
from ..prompts import PromptLibrary
from ..tts import sniff_audio

log = logging.getLogger(__name__)

IMAGE_FORMATS = {"PNG": ("image/png", "png"), "JPEG": ("image/jpeg", "jpg"), "WEBP": ("image/webp", "webp"), "GIF": ("image/gif", "gif")}


class MediaError(ValueError):
    pass


class MediaStore:
    def __init__(self, db: Database, media_dir: Path, config: Config) -> None:
        self.db = db
        self.media_dir = Path(media_dir)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.config = config

    def _record(self, row: dict[str, Any]) -> dict[str, Any]:
        path = Path(row["path"])
        return {
            "id": row["id"],
            "kind": row["kind"],
            "mime_type": row["mime_type"],
            "path": str(path),
            "url": path.resolve().as_uri(),
            "sha256": row["sha256"],
            "size_bytes": row["size_bytes"],
            "width": row.get("width"),
            "height": row.get("height"),
            "duration_ms": row.get("duration_ms"),
            "original_name": row.get("original_name"),
            "created_at": row["created_at"],
        }

    def _insert(self, *, kind: str, mime: str, data: bytes, ext: str, width: int | None = None, height: int | None = None, duration_ms: int | None = None, original_name: str | None = None) -> dict[str, Any]:
        media_id = str(uuid.uuid4())
        folder = self.media_dir / media_id
        folder.mkdir(parents=True, exist_ok=False)
        content_path = folder / f"content.{ext}"
        content_path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        ts = now_iso()
        self.db.insert(
            "media",
            {
                "id": media_id,
                "kind": kind,
                "mime_type": mime,
                "path": str(content_path),
                "sha256": digest,
                "size_bytes": len(data),
                "width": width,
                "height": height,
                "duration_ms": duration_ms,
                "original_name": (original_name or "")[:200] or None,
                "created_at": ts,
                "meta_json": "{}",
            },
        )
        return self.get(media_id) or {}

    def save_image_bytes(self, data: bytes, *, kind: str = "image", original_name: str | None = None) -> dict[str, Any]:
        max_bytes = int(self.config.get("media.max_image_bytes", 6291456))
        if not data:
            raise MediaError("图片数据为空")
        if len(data) > max_bytes * 2:
            raise MediaError("图片文件过大")
        try:
            with Image.open(io.BytesIO(data)) as probe:
                probe.verify()
            image = Image.open(io.BytesIO(data))
            image = ImageOps.exif_transpose(image)
        except Exception as exc:  # noqa: BLE001
            raise MediaError("无法识别的图片格式") from exc
        animated = getattr(image, "is_animated", False)
        if animated:
            image.seek(0)
        has_alpha = image.mode in ("RGBA", "LA", "P")
        if has_alpha and image.mode == "P":
            image = image.convert("RGBA")
        elif image.mode not in ("RGB", "RGBA", "L"):
            image = image.convert("RGB")
        max_side = int(self.config.get("media.max_image_side", 2560))
        if max(image.size) > max_side:
            image.thumbnail((max_side, max_side))
        output = io.BytesIO()
        if has_alpha:
            image.save(output, format="PNG")
            mime, ext = "image/png", "png"
        else:
            if image.mode != "RGB":
                image = image.convert("RGB")
            image.save(output, format="JPEG", quality=90)
            mime, ext = "image/jpeg", "jpg"
        processed = output.getvalue()
        if len(processed) > max_bytes:
            for quality in (80, 70, 60):
                buffer = io.BytesIO()
                image.convert("RGB").save(buffer, format="JPEG", quality=quality)
                processed = buffer.getvalue()
                mime, ext = "image/jpeg", "jpg"
                if len(processed) <= max_bytes:
                    break
        if len(processed) > max_bytes:
            raise MediaError("图片压缩后仍超过大小限制")
        return self._insert(kind=kind, mime=mime, data=processed, ext=ext, width=image.size[0], height=image.size[1], original_name=original_name)

    def save_audio_bytes(self, data: bytes, *, mime: str | None = None, fmt: str | None = None, duration_ms: int | None = None, original_name: str | None = None) -> dict[str, Any]:
        if not data:
            raise MediaError("音频数据为空")
        if len(data) > int(self.config.get("media.max_audio_bytes", 1048576)):
            raise MediaError("音频文件过大")
        sniffed_fmt, sniffed_mime = sniff_audio(data, mime)
        ext = fmt or {"wav": "wav", "mp3": "mp3", "m4a": "m4a", "ogg": "ogg", "flac": "flac"}.get(sniffed_fmt, "bin")
        return self._insert(kind="audio", mime=mime or sniffed_mime, data=data, ext=ext, duration_ms=duration_ms, original_name=original_name)

    def get(self, media_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM media WHERE id=?", (media_id,))
        return self._record(row) if row else None

    def row(self, media_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM media WHERE id=?", (media_id,))

    def read_bytes(self, media_id: str) -> bytes:
        row = self.row(media_id)
        if row is None:
            raise MediaError("媒体不存在")
        try:
            return Path(row["path"]).read_bytes()
        except OSError as exc:
            raise MediaError("媒体文件缺失") from exc

    def as_data_url(self, media_id: str) -> str:
        row = self.row(media_id)
        if row is None:
            raise MediaError("媒体不存在")
        return f"data:{row['mime_type']};base64,{base64.b64encode(self.read_bytes(media_id)).decode('ascii')}"

    def delete(self, media_id: str) -> bool:
        row = self.row(media_id)
        if row is None:
            return False
        self.db.execute("DELETE FROM media WHERE id=?", (media_id,))
        path = Path(row["path"])
        try:
            if path.parent.parent == self.media_dir and path.parent.name == media_id:
                for child in path.parent.iterdir():
                    child.unlink()
                path.parent.rmdir()
            elif path.is_file():
                path.unlink()
        except OSError:
            pass
        return True


class MediaUnderstandingService:
    def __init__(self, db: Database, store: MediaStore, llm: Any, prompts: PromptLibrary, config: Config) -> None:
        self.db = db
        self.store = store
        self.llm = llm
        self.prompts = prompts
        self.config = config

    async def describe_image(self, media_id: str) -> str:
        if not self.llm.is_configured("vision"):
            return ""
        try:
            data_url = await asyncio.to_thread(self.store.as_data_url, media_id)
            prompt = self.prompts.template_text("vision_interaction_prompt")
            text = await self.llm.describe_image(prompt, data_url)
            return (text or "").strip()
        except Exception as exc:  # noqa: BLE001
            log.info("图片理解失败：%s", exc)
            return ""

    async def understand_audio(self, media_id: str) -> dict[str, Any]:
        empty = {"status": "not_understood", "transcript": None, "emotion": None, "sound_description": None}
        if not self.llm.is_configured("audio"):
            return empty
        row = self.store.row(media_id)
        if row is None:
            return empty
        fmt = {"audio/mp4": "mp4", "audio/m4a": "mp4", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav"}.get(str(row["mime_type"]).lower(), str(self.config.get("providers.audio.format") or "mp4"))
        data_uri = await asyncio.to_thread(self.store.as_data_url, media_id)
        prompt = self.prompts.template_text("audio_understanding_prompt")
        retries = int(self.config.get("media.voice_retry_count", 2))
        for attempt in range(1 + max(0, retries) - 1):
            try:
                answer = await asyncio.wait_for(
                    self.llm.understand_audio(prompt, data_uri, audio_format=fmt), timeout=30
                )
                parsed = json.loads(_strip_fence(answer))
                if not isinstance(parsed, dict) or set(parsed) != {"transcript", "emotion", "sound_description"}:
                    raise ValueError("语音理解返回字段不完整")
                transcript = _clean(parsed["transcript"])
                emotion = _clean(parsed["emotion"])
                description = _clean(parsed["sound_description"])
                if transcript is None and description is None:
                    raise ValueError("语音理解没有内容")
                if transcript is None and emotion is not None:
                    raise ValueError("没有转写却提供了情绪")
                return {"status": "understood", "transcript": transcript, "emotion": emotion, "sound_description": description}
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("语音理解失败（第 %s 次）：%s", attempt + 1, exc)
                if attempt + 1 < max(1, retries + 1):
                    await asyncio.sleep(0.5)
        return empty


def _strip_fence(text: str) -> str:
    value = (text or "").strip()
    if value.startswith("```"):
        value = value.strip("`")
        if "\n" in value:
            first, rest = value.split("\n", 1)
            if first.strip().lower() in {"json", "javascript"}:
                value = rest
    return value.strip()


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    return value.strip() or None

