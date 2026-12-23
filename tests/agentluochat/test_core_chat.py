from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import agentluo_lite.interaction.chat.service as chat_module
from agentluo_lite.runtime.core import CoreError
from agentluo_lite.infrastructure.platform.paths import InstallPaths
from agentluo_lite.infrastructure.platform.secrets import SecretBindingError, SecretStore
from tests.agentluochat.conftest import AutoPlayback, configure_one_key, make_core, wait_until


def test_paths_layout_and_dpapi_binding(tmp_path: Path) -> None:
    paths = InstallPaths(tmp_path / "install").ensure()
    profile = paths.ensure_active_profile()
    assert paths.active_version() == profile.version
    assert profile.chat_db.parent == paths.profiles / profile.version
    assert profile.chat_db.is_file() and profile.memory_db.is_file()
    assert (profile.directory / "media").is_dir()
    # 单实例档案：再次 ensure 不新建
    assert paths.ensure_active_profile().version == profile.version
    secrets = SecretStore(paths.secrets_dir)
    secrets.save("chat", "sk-secret", "https://a.example/v1")
    assert secrets.load("chat", "https://a.example/v1/") == "sk-secret"
    with pytest.raises(SecretBindingError):
        secrets.load("chat", "https://b.example/v1")
    # 原始文件不含明文密钥
    raw = (paths.secrets_dir / "secrets.json").read_text(encoding="utf-8")
    assert "sk-secret" not in raw
    assert "blob" in raw


@pytest.mark.asyncio
async def test_one_key_config_verification_and_url_change_drops_key(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        status = core.models_status()
        assert all(not item["ready"] for item in status["purposes"].values())
        await configure_one_key(core)
        status = core.models_status()
        for purpose in ("chat", "function", "image", "tts", "embedding", "rerank"):
            assert status["purposes"][purpose]["ready"], (purpose, status["purposes"][purpose])
            # 保存不等于验证成功
            assert status["purposes"][purpose]["verified"] is False
        # 保存模型配置不代表同意上传参考音频
        with pytest.raises(CoreError, match="参考音频"):
            await core.verify_model("tts")
        assert not backend.requests
        await core.set_tts_consent(True)
        # 验证 embedding / rerank / chat / tts
        for purpose in ("chat", "embedding", "rerank", "tts"):
            result = await core.verify_model(purpose)
            assert result["ok"] is True, result
            assert core.models_status()["purposes"][purpose]["verified"] is True
        # 更换地址但未提供新密钥：旧密钥被移除，不会发送到新地址
        await core.save_manual_model("chat", base_url="https://other.example/v1")
        chat_status = core.models_status()["purposes"]["chat"]
        assert chat_status["ready"] is False and chat_status["has_key"] is False
        assert "API Key" in chat_status["reason"]
        # 新地址 + 新密钥保存后恢复就绪，且验证状态清空
        await core.save_manual_model("chat", base_url="https://other.example/v1", api_key="sk-other")
        chat_status = core.models_status()["purposes"]["chat"]
        assert chat_status["ready"] is True and chat_status["verified"] is False
        # 请求头使用新密钥
        assert core.config.endpoint("chat").api_key == "sk-other"
        # 其他用途未受影响
        assert core.models_status()["purposes"]["function"]["ready"] is True
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_chat_staged_delivery_waits_for_actual_playback(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.set_tts_consent(True)
        playback = AutoPlayback(core, status=lambda event: None)
        backend.chat_responses.append(["[欣喜]第一段话已经足够长了，", "第二段也要好好说出来。", "第三段收个尾～"])
        await core.start()
        await core.send_text("你好呀")
        # 等待第一段交付并开始播放；真实播放完成前不会出现第二段
        await wait_until(lambda: len(playback.plays) == 1)
        rows = core.chat_db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
        assert len(rows) == 1, rows
        assert "第一段话" in rows[0]["content"]
        history = (await core.bootstrap())["history"]["messages"]
        assert history[-1]["replay_path"] == playback.plays[0]["audio_path"]
        assert any(
            event["type"] == "message.updated" and event["message"].get("replay_path") == history[-1]["replay_path"]
            for event in playback.events
        )
        await asyncio.sleep(0.1)
        assert len(playback.plays) == 1
        # 播完第一段后才出现第二段
        await core.playback_ended(playback.plays[0]["play_id"], "completed")
        await wait_until(lambda: len(playback.plays) == 2)
        rows = core.chat_db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
        assert len(rows) == 2
        await core.playback_ended(playback.plays[1]["play_id"], "completed")
        await wait_until(lambda: len(playback.plays) == 3)
        rows = core.chat_db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
        assert len(rows) == 3
        await core.playback_ended(playback.plays[2]["play_id"], "completed")
        await wait_until(lambda: core.chat._current is None and len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) == 3)
        # 轮次结束、记忆正本写入
        round_row = core.chat_db.query_one("SELECT * FROM rounds ORDER BY created_at DESC LIMIT 1")
        assert round_row["status"] == "completed" and round_row["memory_state"] == "written"
        memories = core.memory.list_items()
        assert len(memories) == 2
        # TTS 请求带上参考音频 data URI
        tts_reqs = [r for r in backend.requests if "SpeechSynthesizer" in r["url"]]
        assert len(tts_reqs) == 3
        ref = tts_reqs[0]["body"]["input"]["references"][0]["audio_data"]
        assert ref.startswith("data:audio/wav;base64,")
        assert "@voice1" in tts_reqs[0]["body"]["input"]["text_prompt"]
        await core.clear_cache()
        assert not any(m["replay_path"] for m in (await core.bootstrap())["history"]["messages"])
        assert len([r for r in backend.requests if "SpeechSynthesizer" in r["url"]]) == 3
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_new_message_during_playback_waits_but_is_visible_immediately(paths, backend, monkeypatch) -> None:
    monkeypatch.setattr(chat_module, "WAIT_AFTER_INPUT", 0.05)
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.set_tts_consent(True)

        async def manual_play(event):
            return None  # 手动控制播放完成时刻

        playback = AutoPlayback(core, status=manual_play)
        backend.chat_responses.append(["[欣喜]旧回复的第一段话说完了。", "旧回复的第二段也要说完哦。"])
        backend.chat_responses.append("[温柔]这是新消息的回答呀。")
        await core.start()
        await core.send_text("第一句话")
        await wait_until(lambda: len(playback.plays) == 1)
        first_play = playback.plays[0]
        # 旧回复播放中发送新消息：新消息立刻保存/展示，但旧回复第二段仍不可见，也不生成新回复
        await core.send_text("第二句话")
        await wait_until(lambda: len(core.chat_db.query("SELECT * FROM messages WHERE role='user'")) == 2)
        await asyncio.sleep(0.15)
        assert len(playback.plays) == 1
        assert len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) == 1
        # 旧回复第一段播完 → 第二段出现；此时仍不应生成新回答
        await core.playback_ended(first_play["play_id"], "completed")
        await wait_until(lambda: len(playback.plays) == 2)
        assert len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) == 2
        # 第二段播完 → 旧轮结束 → 新批次生成
        await core.playback_ended(playback.plays[1]["play_id"], "completed")
        await wait_until(lambda: len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) == 3)
        rows = core.chat_db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
        assert "新消息的回答" in rows[2]["content"]
        await wait_until(lambda: len(playback.plays) >= 3)
        await core.playback_ended(playback.plays[2]["play_id"], "completed")
        await wait_until(lambda: core.chat._current is None)
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_new_input_before_first_segment_cancels_and_merges_without_duplicates(paths, backend, monkeypatch) -> None:
    monkeypatch.setattr(chat_module, "WAIT_AFTER_INPUT", 0.05)
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        playback = AutoPlayback(core, status="completed")
        # 第一个生成慢：先等一小会儿再出正文
        slow_started = asyncio.Event()

        original_chat_stream = core.client.chat_stream

        async def delayed_stream(purpose, messages, **kwargs):
            if purpose == "chat":
                text = "".join(str(m.get("content") or "") for m in messages)
                if "第一条消息" in text and "第二条消息" not in text:
                    slow_started.set()
                    await asyncio.sleep(2.0)
            async for chunk in original_chat_stream(purpose, messages, **kwargs):
                yield chunk

        core.client.chat_stream = delayed_stream  # type: ignore[method-assign]
        backend.chat_responses.append("[中性]这是合并后的最终回答哦。")
        await core.start()
        await core.send_text("第一条消息")
        await asyncio.wait_for(slow_started.wait(), timeout=3)
        # 首段正式出现前发送新消息：旧生成被取消，两条消息合并成新批次
        await core.send_text("第二条消息")
        await wait_until(lambda: any(e["type"] == "present_segment" for e in playback.events))
        await wait_until(lambda: core.chat._current is None)
        rows = core.chat_db.query("SELECT * FROM messages ORDER BY seq")
        user_rows = [r for r in rows if r["role"] == "user"]
        assert [r["content"] for r in user_rows] == ["第一条消息", "第二条消息"]
        assert all(r["round_id"] is not None for r in user_rows)
        assistant_rows = [r for r in rows if r["role"] == "assistant"]
        assert len(assistant_rows) == 1
        # 只有一次聊天请求，且包含两条用户消息
        chat_requests = [r for r in backend.requests if r["url"].endswith("/chat/completions") and r["body"].get("stream")]
        assert len(chat_requests) == 1
        prompt = json.dumps(chat_requests[0]["body"]["messages"], ensure_ascii=False)
        assert "第一条消息" in prompt and "第二条消息" in prompt
        # 取消的旧轮没有残留 memory
        rounds = core.chat_db.query("SELECT * FROM rounds")
        assert any(r["status"] == "cancelled" for r in rounds)
        assert len(core.memory.list_items()) == 2
    finally:
        await core.shutdown()
