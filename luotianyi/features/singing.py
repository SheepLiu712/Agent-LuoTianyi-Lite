from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Config
from ..core.db import Database
from ..core.jsonutil import parse_json
from ..core.timeutil import now_iso
from ..prompts import PromptLibrary
from ..reply_text import SingingSegment

log = logging.getLogger(__name__)


@dataclass
class SingingPlan:
    segment: SingingSegment | None
    context: str
    kind: str = "no_sing"
    extra_followup: str = ""


class SingingService:
    """本地曲库演唱：读取上游兼容曲库目录，显式点歌或 LLM 选歌，最久未唱轮换。"""

    def __init__(
        self,
        db: Database,
        config: Config,
        prompts: PromptLibrary,
        llm: Any,
        singing_dir: Path,
        *,
        paths_config: str = "singing.resource_path",
    ) -> None:
        self.db = db
        self.config = config
        self.prompts = prompts
        self.llm = llm
        configured = str(config.get(paths_config) or "").strip()
        self.singing_dir = Path(configured) if configured else Path(singing_dir)

    # ---------- 曲库扫描 ----------
    def _songs_root(self) -> Path:
        return self.singing_dir / "songs"

    def _load_metadata(self) -> dict[str, Any]:
        path = self.singing_dir / "metadata.json"
        if not path.is_file():
            return {"wished_songs": {}, "recently_learned": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("bad metadata")
            data.setdefault("wished_songs", {})
            data.setdefault("recently_learned", [])
            return data
        except Exception:  # noqa: BLE001
            return {"wished_songs": {}, "recently_learned": []}

    def _save_metadata(self, data: dict[str, Any]) -> None:
        path = self.singing_dir / "metadata.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".singmeta-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _parse_song(self, directory: Path) -> dict[str, Any] | None:
        name = directory.name
        json_path = directory / f"{name}.json"
        if not json_path.is_file():
            return None
        audio = directory / f"{name}.cleaned.mp3"
        if not audio.is_file():
            audio = directory / f"{name}.mp3"
        if not audio.is_file():
            return None
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        segments = []
        for index, segment in enumerate(data.get("segments") or []):
            if not isinstance(segment, dict):
                continue
            try:
                start = float(segment.get("start_time"))
                end = float(segment.get("end_time"))
            except (TypeError, ValueError):
                continue
            if end <= start:
                continue
            lines = []
            for line in segment.get("lyrics") or []:
                if isinstance(line, dict):
                    content = str(line.get("content") or "").strip()
                else:
                    content = str(line).strip()
                if content:
                    lines.append(content)
            segments.append({"index": index, "description": str(segment.get("description") or f"段落{index + 1}"), "start": start, "end": end, "lines": lines})
        if not segments:
            return None
        title = str(data.get("title") or name)
        aliases = [str(a) for a in (data.get("aliases") or []) if str(a).strip()]
        return {"song_id": name, "title": title, "aliases": aliases, "emotion_tags": list(data.get("emotion_tags") or []), "audio_path": str(audio), "segments": segments}

    def catalog(self) -> list[dict[str, Any]]:
        root = self._songs_root()
        if not root.is_dir():
            return []
        songs: list[dict[str, Any]] = []
        for directory in sorted(root.iterdir(), key=lambda p: p.name):
            if directory.is_dir():
                song = self._parse_song(directory)
                if song:
                    songs.append(song)
        return songs

    def _public_song(self, song: dict[str, Any]) -> dict[str, Any]:
        return {
            "song_id": song["song_id"],
            "title": song["title"],
            "aliases": song["aliases"],
            "emotion_tags": song["emotion_tags"],
            "segment_count": len(song["segments"]),
        }

    # ---------- 点歌 ----------
    def _match_song(self, text: str, catalog: list[dict[str, Any]]) -> dict[str, Any] | None:
        lowered = text.lower()
        best: tuple[int, dict[str, Any]] | None = None
        for song in catalog:
            names = [song["song_id"], song["title"], *song["aliases"]]
            for name in names:
                if name and name.lower() in lowered:
                    score = len(name)
                    if best is None or score > best[0]:
                        best = (score, song)
        if best:
            return best[1]
        return None

    def _pick_segment(self, song: dict[str, Any]) -> dict[str, Any]:
        key = f"singing_last:{song['song_id']}"
        last = self.db.scalar("SELECT value FROM kv WHERE key=?", (key,), default="")
        segments = song["segments"]
        if not last:
            return segments[0]
        try:
            values = [int(x) for x in str(last).split(",")]
            last_index = values[-1] if values else -1
        except ValueError:
            last_index = -1
        following = [s for s in segments if s["index"] > last_index]
        return following[0] if following else segments[0]

    def _segment_to_singing(self, song: dict[str, Any], segment: dict[str, Any]) -> SingingSegment:
        lyrics = "\n".join(segment["lines"]) or segment["description"]
        return SingingSegment(
            song_id=song["song_id"],
            title=song["title"],
            segment_name=segment["description"],
            lyrics=lyrics,
            song_lines=tuple(segment["lines"]),
            audio_path=song["audio_path"],
            start_ms=int(segment["start"] * 1000),
            end_ms=int(segment["end"] * 1000),
        )

    def record_played(self, segment: SingingSegment) -> None:
        key = f"singing_last:{segment.song_id}"
        song = next((s for s in self.catalog() if s["song_id"] == segment.song_id), None)
        if song is None:
            return
        index = next((seg["index"] for seg in song["segments"] if seg["description"] == segment.segment_name), -1)
        previous = self.db.scalar("SELECT value FROM kv WHERE key=?", (key,), default="")
        values = [v for v in str(previous).split(",") if v.strip()][-4:]
        values.append(str(index))
        self.db.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, ",".join(values)),
        )

    def add_wish(self, song_name: str) -> tuple[bool, str]:
        clean = (song_name or "").strip().strip("《》")
        if not clean:
            return False, "歌名不能为空"
        if any(token in clean for token in ("..", "/", "\\")) or len(clean) > 60:
            return False, "歌名非法"
        data = self._load_metadata()
        wished = data.setdefault("wished_songs", {})
        if clean in wished:
            wished[clean]["request_count"] = int(wished[clean].get("request_count") or 0) + 1
            wished[clean]["last_requested"] = now_iso()
            self._save_metadata(data)
            return True, "已经在愿望清单里啦"
        wished[clean] = {
            "safe_name": clean,
            "unified_name": clean,
            "request_count": 1,
            "first_requested": now_iso(),
            "last_requested": now_iso(),
            "attempt_count": 0,
            "status": "pending",
        }
        self._save_metadata(data)
        return True, "已经记进愿望清单，等学会新歌就唱给你听"

    async def _plan_with_llm(self, user_text: str, catalog: list[dict[str, Any]]) -> SingingPlan | None:
        if not self.llm.is_configured("assist", require_key=False) or not catalog:
            return None
        recent_rows = self.db.query("SELECT value FROM kv WHERE key LIKE 'singing_last:%' ORDER BY key")
        recent = [r["value"] for r in recent_rows][-5:]
        planning_context = json.dumps(
            {
                "user_input": user_text,
                "capability_catalog": [self._public_song(s) for s in catalog[: int(self.config.get("singing.max_planning_catalog", 120))]],
                "recently_sung_segment_keys": recent,
            },
            ensure_ascii=False,
        )
        try:
            prompt = self.prompts.render("singing_selection_prompt", planning_context=planning_context)
            answer = await self.llm.chat(
                [{"role": "user", "content": prompt}], provider="assist", json_mode=True, temperature=0.2, max_tokens=300
            )
            data = parse_json(answer)
        except Exception as exc:  # noqa: BLE001
            log.info("演唱规划 LLM 不可用：%s", exc)
            return None
        if not isinstance(data, dict) or not isinstance(data.get("kind"), str):
            return None
        kind = data["kind"]
        if kind == "sing":
            song = next((s for s in catalog if s["song_id"] == data.get("song_id")), None)
            if song is None:
                return SingingPlan(None, "当前曲库没有这首歌。", kind="no_match")
            segment = self._pick_segment(song)
            verified = self._segment_to_singing(song, segment)
            context = json.dumps(
                {"kind": "sing", "song_id": song["song_id"], "title": song["title"], "segment": segment["description"], "lyrics_preview": segment["lines"][:2]},
                ensure_ascii=False,
            )
            return SingingPlan(verified, context, kind="sing")
        if kind == "request_learning":
            song_name = str(data.get("song_name") or "").strip()
            if not song_name:
                return SingingPlan(None, "用户想学新歌但没说歌名，请先问清楚歌名。", kind="clarify")
            ok, message = self.add_wish(song_name)
            context = f"用户点了还没有资源的歌《{song_name}》：{message}。"
            return SingingPlan(None, context, kind="request_learning")
        if kind == "clarify":
            name = data.get("song_name")
            context = f"需要向用户确认想听的歌曲版本：{name or '请补充歌名'}。" if name else "需要向用户确认想听什么歌。"
            return SingingPlan(None, context, kind="clarify")
        if kind == "no_match":
            return SingingPlan(None, "曲库里暂时没有合适的歌曲资源，请如实告诉用户。", kind="no_match")
        return None

    async def prepare(self, user_text: str) -> SingingPlan | None:
        text = (user_text or "").strip()
        if not text:
            return None
        catalog = await asyncio.to_thread(self.catalog)
        explicit = re.match(r"^[/／]唱\s+(.+)$", text) or re.match(r"^(?:点歌|唱一首|唱首歌|唱)\s*[：: ]?\s*(.+)$", text)
        if explicit:
            name = explicit.group(1).strip()
            song = self._match_song(name, catalog)
            if song is None:
                ok, message = self.add_wish(name)
                if ok:
                    return SingingPlan(None, f"用户点歌《{name}》，但曲库还没有这首歌：{message}。请如实告诉用户已经记下愿望，不能假装已经会唱。", kind="request_learning")
                return SingingPlan(None, f"点歌失败：{message}", kind="no_match")
            segment = self._pick_segment(song)
            verified = self._segment_to_singing(song, segment)
            context = json.dumps({"kind": "sing", "song_id": song["song_id"], "title": song["title"], "segment": segment["description"]}, ensure_ascii=False)
            return SingingPlan(verified, context, kind="sing")
        if "唱" not in text and "歌" not in text and "曲" not in text:
            return None
        if bool(self.config.get("singing.enable_llm_intent", True)):
            return await self._plan_with_llm(text, catalog)
        return None

    def catalog_view(self) -> dict[str, Any]:
        songs = self.catalog()
        metadata = self._load_metadata()
        return {
            "path": str(self.singing_dir),
            "songs": [self._public_song(s) for s in songs],
            "wished_songs": metadata.get("wished_songs", {}),
            "recently_learned": metadata.get("recently_learned", []),
        }

