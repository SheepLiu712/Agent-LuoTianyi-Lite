from __future__ import annotations

from pathlib import Path

import pytest

from luotianyi.app_paths import AppPaths
from luotianyi.engine import Engine
from tests.fakes import ScriptedLLM, ScriptedTTS


@pytest.mark.asyncio
async def test_engine_bootstrap_dispatch_and_shutdown(tmp_path: Path) -> None:
    paths = AppPaths.detect(tmp_path / "home", root=Path(__file__).resolve().parent.parent)
    llm = ScriptedLLM([["[欣喜]你好呀，很高兴见到你！"]])
    tts = ScriptedTTS(configured=False)
    engine = Engine(paths, llm=llm, tts=tts)
    await engine.start()
    try:
        boot = await engine.bootstrap()
        assert boot["character"]["character_name"] == "洛天依"
        assert len(boot["world"]["tasks"]) == 8
        assert {t["key"] for t in boot["world"]["tasks"]} == {
            "bili_dynamic_fetcher", "dynamic_interaction", "diary", "citywalk",
            "song_knowledge", "auto_song_learner", "qq_music_credential_refresh", "expired_event_cleanup",
        }
        # 首次启动触发世界任务仅一次，且有业务跳过/失败记录，不会阻塞启动
        started = await engine.dispatch("chat.send_text", {"text": "你好"})
        assert started["round_id"]
        await engine.chat.wait_idle()
        history = await engine.dispatch("chat.history", {"limit": 10})
        assert any(m["role"] == "assistant" and "很高兴见到你" in m["content"] for m in history["messages"])
        prefs = await engine.dispatch("preferences.submit", {"patch": {"address": "阿洛"}})
        assert prefs["effective"]["address"] == "阿洛"
        saved = await engine.dispatch("settings.save", {"patch": {"ui": {"font_size": 16}}})
        assert saved["config"]["ui"]["font_size"] == 16
        assert engine.config.get("ui.font_size") == 16
        test = await engine.dispatch("settings.test_model", {"purpose": "realtime"})
        assert test["ok"] is False
        unknown = await engine.dispatch("app.ping", {})
        assert unknown["pong"] is True
        with pytest.raises(ValueError, match="未知方法"):
            await engine.dispatch("nope", {})
    finally:
        await engine.stop()
