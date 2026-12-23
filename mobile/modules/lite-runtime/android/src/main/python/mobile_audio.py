"""原生播放与正式聊天轮次的适配，字节不经过页面。"""
import asyncio
import logging
import uuid

log = logging.getLogger(__name__)


class MobileAudio:
    def __init__(self, core, device, publish):
        self.core = core
        self.device = device
        self.publish = publish
        self.plays = {}
        self.active = None
        self.progress = (0, 0)

    def state(self):
        position, level = self.progress
        item = self.plays.get(self.active, {})
        lyric = next((line["text"] for line in item.get("lines", [])
                      if line["start_ms"] <= position < line["end_ms"]), "")
        return {"message_id": item.get("message_id"), "level": level, "lyrics": lyric,
                "play_id": self.active, "kind": item.get("kind")}

    async def start(self, event):
        play_id = event["play_id"]
        version = self.core.profile.version
        self.plays[play_id] = dict(event, version=version)
        try:
            accepted = self.device.play(play_id, event["kind"], event["audio_path"], self.core.config.volume())
        except Exception as exc:
            log.error("启动播放失败 %s", type(exc).__name__)
            await self.signal(play_id, "failed", 0, 0)
            return
        if accepted:
            self.active = play_id
            self.progress = (0, 0)
            self.publish("audio", self.state())
        else:
            await self.signal(play_id, "stopped", 0, 0)

    async def consume(self, event):
        name, play_id = event["type"], event["play_id"]
        if name == "play":
            await self.start(event)
        elif name == "play_stop":
            self.device.stop(play_id)
        elif play_id in self.plays:
            try:
                await asyncio.to_thread(self.device.write, play_id, event["pcm"])
            except Exception as exc:
                log.error("音频写入失败 %s", type(exc).__name__)
                await self.signal(play_id, "failed", 0, 0)
                self.device.stop(play_id)

    async def signal(self, play_id, state, position, level):
        item = self.plays.get(play_id)
        if not item:
            return
        current = item["version"] == self.core.profile.version
        if state in {"started", "progress"}:
            if current and self.active == play_id:
                self.progress = (position, level)
                self.publish("audio", self.state())
            return
        del self.plays[play_id]
        if self.active == play_id:
            self.active = None
            self.progress = (0, 0)
            if current:
                self.publish("audio", self.state())
        if not current:
            return
        if item["kind"] in {"say", "sing"}:
            await self.core.playback_ended(play_id, state)
            if state == "stopped":
                await self.core.stop_playback(expected_play_id=play_id)
        elif state == "failed":
            self.publish("playback.error", {"error": "本地音频播放失败"})

    async def stop(self, play_id):
        if play_id and self.active == play_id:
            self.device.stop(play_id)
            if self.plays[play_id]["kind"] in {"say", "sing"}:
                await self.core.stop_playback(expected_play_id=play_id)
        return {"ok": True}

    async def replay(self, message_id):
        row = self.core.chat_db.get_message(message_id)
        if row is None:
            raise ValueError("消息不存在")
        message = self.core.chat.message_view(row)
        path = message["replay_path"]
        media = message.get("media") or {}
        if media.get("available") and media["mime_type"].startswith("audio/"):
            path = media["path"]
        if not path:
            raise ValueError("录音不可用，不会重新合成")
        await self.start(dict(play_id=uuid.uuid4().hex, kind="replay", message_id=message_id, audio_path=path))
        return {"ok": True}
