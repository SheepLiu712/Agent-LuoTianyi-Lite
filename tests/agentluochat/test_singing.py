from __future__ import annotations

import io
import json
import sqlite3
import wave
from pathlib import Path

import pytest

from tests.agentluochat.conftest import AutoPlayback, configure_one_key, make_core, wait_until


def _tone_wav(seconds: float = 2.0, rate: int = 16000) -> bytes:
    import math
    import struct

    frames = bytearray()
    for i in range(int(seconds * rate)):
        sample = int(6000 * math.sin(2 * math.pi * 440 * i / rate))
        frames.extend(struct.pack("<h", sample))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(bytes(frames))
    return buffer.getvalue()


def _write_pack(resources: Path) -> Path:
    pack = resources / "song_pack"
    audio = pack / "segments" / "s_star" / "seg01.wav"
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(_tone_wav(2.0))
    catalog = {
        "pack_version": 1,
        "songs": [
            {
                "song_id": "s_star",
                "title": "测试小星星",
                "aliases": ["小星星"],
                "emotion_tags": ["开心"],
                "segments": [
                    {
                        "segment_id": "seg01",
                        "description": "第一段",
                        "audio_rel_path": "segments/s_star/seg01.wav",
                        "duration_ms": 2000,
                        "lines": [
                            {"start_ms": 0, "end_ms": 800, "text": "一闪一闪亮晶晶"},
                            {"start_ms": 800, "end_ms": 1600, "text": "满天都是小星星"},
                        ],
                    }
                ],
            }
        ],
    }
    knowledge = [
        {"name": "只有资料的歌", "aliases": [], "intro": "这是一首只在资料库里的歌。", "lyrics": "资料歌词第一句"},
        {"name": "测试小星星", "aliases": ["小星星"], "intro": "一首用于测试的儿歌。", "lyrics": "一闪一闪亮晶晶"},
    ]
    (pack / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    (pack / "knowledge.json").write_text(json.dumps(knowledge, ensure_ascii=False), encoding="utf-8")
    return pack


@pytest.mark.asyncio
async def test_missing_pack_is_honest_and_never_learns(paths, backend) -> None:
    core = make_core(paths, backend)
    try:
        view = core.singing.catalog_view()
        assert view["packaged"] is False and view["songs"] == []
        plan = await core.singing.prepare("唱一首小星星")
        assert plan is not None and plan.kind == "no_match" and plan.segment is None
        assert "不能唱" in plan.context and "不承诺" in plan.context
        plan2 = await core.singing.prepare("你会唱什么歌呀")
        assert plan2 is not None and plan2.kind == "no_sing" and plan2.segment is None
        assert not [r for r in backend.requests if "SpeechSynthesizer" in r["url"]]
    finally:
        await core.shutdown()


@pytest.mark.asyncio
async def test_singing_catalog_question_and_explicit_song_flow(paths, backend, monkeypatch) -> None:
    from agentluo_lite import chat as chat_module

    monkeypatch.setattr(chat_module, "WAIT_AFTER_INPUT", 0.05)
    _write_pack(paths.resources)
    core = make_core(paths, backend)
    try:
        await configure_one_key(core)
        await core.set_tts_consent(True)
        view = core.singing.catalog_view()
        assert view["packaged"] is True and view["songs"][0]["title"] == "测试小星星"
        assert view["knowledge_count"] == 2
        playback = AutoPlayback(core, status="completed")
        await core.start()

        # 询问会唱什么：只回答能力，不播放
        backend.function_responses.append(json.dumps({"kind": "no_sing"}, ensure_ascii=False))
        backend.chat_responses.append("[欣喜]人家会唱《测试小星星》的一小段哦～")
        await core.send_text("你会唱什么歌呀")
        await wait_until(lambda: core.chat._current is None and len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) == 1)
        assert not any(p["kind"] == "sing" for p in playback.plays)
        selection_calls = [r for r in backend.requests if r["url"].endswith("/chat/completions") and not r["body"].get("stream")]
        assert selection_calls
        sel_prompt = json.dumps(selection_calls[-1]["body"]["messages"], ensure_ascii=False)
        assert "测试小星星" in sel_prompt and "s_star" in sel_prompt and "seg01" in sel_prompt
        chat_prompt = json.dumps([r for r in backend.requests if r["url"].endswith("/chat/completions") and r["body"].get("stream")][-1]["body"]["messages"], ensure_ascii=False)
        assert "测试小星星" in chat_prompt  # 固定曲库能力上下文

        # 点名曲库内歌曲：文本说明 + <sing/> 触发预裁剪片段播放，带逐行歌词与唱歌表情
        backend.chat_responses.append("[欣喜]好呀，那就唱一小段给你听～\n<sing/>")
        await core.send_text("唱一首测试小星星")
        await wait_until(lambda: core.chat._current is None and len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) == 3)
        rows = core.chat_db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
        assert rows[1]["kind"] == "text" and rows[2]["kind"] == "sing"
        assert "测试小星星" in rows[2]["content"]
        meta = json.loads(rows[2]["meta_json"])
        assert meta["sing"]["song_id"] == "s_star" and meta["sing"]["segment_id"] == "seg01"
        sing_plays = [p for p in playback.plays if p["kind"] == "sing"]
        assert len(sing_plays) == 1
        assert sing_plays[0]["expression"] == "唱歌"
        assert [line["text"] for line in sing_plays[0]["lines"]] == ["一闪一闪亮晶晶", "满天都是小星星"]
        assert sing_plays[0]["lines"][1]["start_ms"] == 800
        assert str(paths.resources / "song_pack" / "segments" / "s_star" / "seg01.wav") == sing_plays[0]["audio_path"]
        assert core.chat_db.get_kv("singing_recent", "[]") != "[]"
        # 唱段是离线预裁剪音频：没有为唱段调用 TTS
        tts_reqs = [r for r in backend.requests if "SpeechSynthesizer" in r["url"]]
        assert len(tts_reqs) == 2  # 只朗读两段文字回复

        # 曲库外歌曲 + 只有资料的歌：不播放、不下载、不承诺学歌，且提供固定资料
        backend.chat_responses.append("[温柔]这首人家现在还不能唱呢，换一首我会唱的吧～")
        await core.send_text("唱一首只有资料的歌")
        await wait_until(lambda: core.chat._current is None and len(core.chat_db.query("SELECT * FROM messages WHERE role='assistant'")) >= 5 and not core.chat._pending)
        rows_after = core.chat_db.query("SELECT * FROM messages WHERE role='assistant' ORDER BY seq")
        assert any("换一首我会唱的吧" in r["content"] for r in rows_after)
        assert not any(p["kind"] == "sing" for p in playback.plays[1:] if p not in sing_plays)
        reqs = [r for r in backend.requests if r["url"].endswith("/chat/completions") and r["body"].get("stream")]
        prompt = json.dumps(reqs[-1]["body"]["messages"], ensure_ascii=False)
        assert "只在资料库里的歌" in prompt and "不能唱" in prompt
        assert len(core.chat_db.query("SELECT * FROM messages WHERE kind='sing'")) == 1
    finally:
        await core.shutdown()


def test_build_song_pack_tool(tmp_path) -> None:
    import soundfile as sf
    import tools.build_song_pack as builder

    # 源歌曲目录：合成 12 秒音频（扩展名模仿旧库的 .cleaned.mp3，内容为 WAV，soundfile 可解码）
    src = tmp_path / "src"
    song_dir = src / "songs" / "星星测试"
    song_dir.mkdir(parents=True)
    rate = 16000
    import numpy as np

    t = np.arange(rate * 12) / rate
    samples = 0.2 * np.sin(2 * np.pi * 330 * t)
    sf.write(str(song_dir / "星星测试.cleaned.mp3"), samples.astype("float32"), rate, format="WAV")
    song_json = {
        "title": "星星测试",
        "segments": [
            {
                "description": "有效段",
                "start_time": 1.0,
                "end_time": 4.0,
                "lyrics": [{"duration": 1.0, "content": "第一句"}, {"duration": 1.5, "content": "第二句"}],
            },
            {
                "description": "越界段",
                "start_time": 10.0,
                "end_time": 14.0,
                "lyrics": [{"duration": 1.0, "content": "越界"}],
            },
            {
                "description": "歌词越界",
                "start_time": 5.0,
                "end_time": 7.0,
                "lyrics": [{"duration": 3.0, "content": "太久了"}],
            },
        ],
    }
    (song_dir / "星星测试.json").write_text(json.dumps(song_json, ensure_ascii=False), encoding="utf-8")
    kdb = tmp_path / "knowledge.db"
    conn = sqlite3.connect(kdb)
    conn.execute("CREATE TABLE songs (uuid TEXT, name TEXT, safe_name TEXT, uploader TEXT, singers TEXT, introduction TEXT, lyrics TEXT)")
    conn.execute("INSERT INTO songs VALUES (?,?,?,?,?,?,?)", ("u1", "星星测试", "xingxing", "p主", "洛天依", "测试简介", "第一句第二句"))
    conn.commit()
    conn.close()
    out = tmp_path / "resources" / "song_pack"
    report = builder.build(knowledge_db=kdb, songs_dir=src, output=out)
    assert report["ok"] is True and report["included_songs"] == 1 and report["included_segments"] == 1
    assert len(report["excluded_segments"]) == 2
    assert any("越过音频" in e["reason"] or "超出" in e["reason"] for e in report["excluded_segments"])
    catalog = json.loads((out / "catalog.json").read_text(encoding="utf-8"))
    song = catalog["songs"][0]
    assert song["title"] == "星星测试" and len(song["segments"]) == 1
    seg = song["segments"][0]
    assert seg["duration_ms"] == 3000 and seg["lines"][0] == {"start_ms": 0, "end_ms": 1000, "text": "第一句"}
    assert seg["lines"][1] == {"start_ms": 1000, "end_ms": 2500, "text": "第二句"}
    info = sf.info(str(out / seg["audio_rel_path"]))
    assert abs(info.frames / info.samplerate - 3.0) < 0.05
    assert str(tmp_path) not in (out / "catalog.json").read_text(encoding="utf-8")
    knowledge = json.loads((out / "knowledge.json").read_text(encoding="utf-8"))
    assert knowledge[0]["name"] == "星星测试" and knowledge[0]["intro"] == "测试简介"
    # 工具为只读运行时提供符合契约的产物
    from agentluo_lite.singing import SingingService

    class _Dummy:
        pass

    service = SingingService(out.parent, _Dummy(), _Dummy(), _Dummy(), _Dummy())  # type: ignore[arg-type]
    assert service.catalog_view()["packaged"] is True


def test_packaged_song_pack_contract() -> None:
    """随包真实歌曲包满足只读契约：音频存在、时长与逐行歌词边界正确、资料库可读。"""
    import soundfile as sf

    root = Path(__file__).resolve().parents[2] / "resources" / "song_pack"
    catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    knowledge = json.loads((root / "knowledge.json").read_text(encoding="utf-8"))
    assert catalog["pack_version"] == 1 and len(knowledge) >= 3000
    titles = {song["title"] for song in catalog["songs"]}
    assert {"66CCFF", "纯蓝"} <= titles
    segment_total = 0
    for song in catalog["songs"]:
        assert song["song_id"] and song["segments"]
        for seg in song["segments"]:
            audio = (root / seg["audio_rel_path"]).resolve()
            assert root.resolve() in audio.parents and audio.is_file()
            info = sf.info(str(audio))
            duration_ms = int(round(info.frames / info.samplerate * 1000))
            assert abs(duration_ms - int(seg["duration_ms"])) <= 50
            previous_start = -1
            previous_end = -1
            for line in seg["lines"]:
                assert isinstance(line["text"], str) and line["text"].strip()
                start, end = int(line["start_ms"]), int(line["end_ms"])
                assert 0 <= start < end <= duration_ms
                assert start >= previous_start and start >= previous_end  # 行顺序递增且不重叠
                previous_start, previous_end = start, end
            segment_total += 1
    assert segment_total == 11
