from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from luotianyi.config import Config, build_default_config
from luotianyi.prompts import PromptLibrary
from luotianyi.reply_text import (
    SingingCue,
    SingingSegment,
    StreamingReplyParser,
    ToneMapper,
    build_sound_content,
    parse_full_reply,
)
from luotianyi.tts import GPTSoVITSProvider, TTSError, TTSService, sniff_audio

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
WAV = b"RIFF" + b"\x00\x00\x00\x00" + b"WAVEfmt " + b"\x00" * 20
MP3 = b"ID3" + b"\x00" * 40


def mapper() -> ToneMapper:
    library = PromptLibrary(ASSETS)
    return ToneMapper(library.tone_mapping)


def test_prompt_library_loads_persona_and_renders_reply_template() -> None:
    library = PromptLibrary(ASSETS)
    assert library.character_name == "洛天依"
    assert library.character_persona
    template = library.reply_template("reply_glm_v471")
    variables = template.get_variables()
    for name in ("extra_knowledge", "conversation_history", "reply_topic", "user_persona"):
        assert name in variables
    messages = template.render(
        user_persona="喜欢音乐",
        preference_context="",
        extra_knowledge="无",
        conversation_history="（无）",
        reply_topic="你好",
        current_time="2026-12-20 14:00",
        address_instruction="没有约定称呼。",
        proactive=False,
        singing_context="",
        singing_required=False,
    )
    assert len(messages) == 2
    assert messages[0]["role"] == "system"
    assert "本轮称呼规则" in messages[1]["content"]
    assert "你好" in messages[1]["content"]


def test_tone_mapper_handles_aliases_modifiers_and_fallback() -> None:
    tone = mapper()
    assert tone.map("欣喜") == ("卖萌", "happy")
    assert tone.map("温柔") == ("温柔脸", "tender")
    assert tone.map("难过") == ("难过脸", "sad")  # alias -> 伤心
    assert tone.map("真的非常开心呀") == ("微笑脸", "happy")
    assert tone.map("完全不认识的词") == ("微笑脸", "happy")
    assert tone.map("") == ("微笑脸", "happy")
    assert tone.map("生气") == ("生气脸", "angry")


def test_build_sound_content_strips_actions_and_fixes_ge() -> None:
    assert build_sound_content("（轻声）你好呀，今天咯") == "你好呀，今天啰"
    assert build_sound_content("(眨眼)  (微笑) 早上好") == "早上好"


def test_streaming_parser_splits_by_sentence_and_tone() -> None:
    parser = StreamingReplyParser(mapper())
    chunks: list = []
    for piece in ["[欣喜]今天天气真不错", "呢，我们", "出去走走吧！", "\n[温柔]", "不过记得带伞哦～"]:
        chunks.extend(parser.feed(piece))
    chunks.extend(parser.finish())
    contents = [c.content for c in chunks]
    assert contents == ["今天天气真不错呢，", "我们出去走走吧！", "不过记得带伞哦～"]
    assert chunks[0].expression == "卖萌"
    assert chunks[2].expression == "温柔脸"


def test_streaming_parser_drops_action_tags_and_keeps_parentheses() -> None:
    parser = StreamingReplyParser(mapper())
    drafts = list(parser.feed("[中性]（开心地）好呀，今天一起玩吧。[sing]后面跟着的台词不要了。\n[中性]下一句也要好好说哦！"))
    drafts.extend(parser.finish())
    assert [d.content for d in drafts][0] == "（开心地）好呀，今天一起玩吧。"
    assert [d.sound_content for d in drafts][0] == "好呀，今天一起玩吧。"
    assert all("后面跟着" not in d.content for d in drafts)
    assert any("下一句" in d.content for d in drafts)


def test_streaming_parser_errors_on_malformed_output() -> None:
    with pytest.raises(ValueError, match="未闭合"):
        p = StreamingReplyParser(mapper())
        list(p.feed("[欣喜你好"))
        p.finish()
    with pytest.raises(ValueError, match="未闭合"):
        p = StreamingReplyParser(mapper())
        list(p.feed("[中性]（开心好呀，今天一起玩吧。"))
        p.finish()
    with pytest.raises(ValueError, match="缺少情绪标识符"):
        StreamingReplyParser(mapper()).finish()
    with pytest.raises(ValueError, match="不能为空"):
        list(StreamingReplyParser(mapper()).feed("[]你好"))


def test_singing_protocol_requires_cue_on_own_line() -> None:
    segment = SingingSegment(song_id="s1", title="纸飞机", segment_name="副歌", lyrics="飞吧飞吧纸飞机")
    parser = StreamingReplyParser(mapper(), segment=segment)
    items = list(parser.feed("[欣喜]这首歌送给你呀。\n<sing/>\n[温柔]希望你喜欢哦～"))
    items.extend(parser.finish())
    assert any(isinstance(i, SingingCue) for i in items)
    drafts = [i for i in items if not isinstance(i, SingingCue)]
    assert drafts[0].content == "这首歌送给你呀。"

    with pytest.raises(ValueError, match="必须独占一行"):
        list(StreamingReplyParser(mapper(), segment=segment).feed("[欣喜]你好呀<sing/>刚才那句。\n"))
    with pytest.raises(ValueError, match="缺少演唱占位符"):
        p = StreamingReplyParser(mapper(), segment=segment)
        list(p.feed("[欣喜]我不唱啦，我们聊点别的吧。\n"))
        p.finish()
    with pytest.raises(ValueError, match="未授权或重复的演唱占位符"):
        list(StreamingReplyParser(mapper()).feed("[欣喜]你好呀，要开心哦。\n<sing/>\n"))


def test_parse_full_reply_returns_drafts() -> None:
    drafts = parse_full_reply("[中性]第一句话说得挺长的，第二句话也挺长。\n[欣喜]好耶！", mapper())
    assert len(drafts) == 3


def test_sniff_audio_detects_common_formats() -> None:
    assert sniff_audio(WAV) == ("wav", "audio/wav")
    assert sniff_audio(MP3) == ("mp3", "audio/mpeg")
    assert sniff_audio(b"OggS1234")[0] == "ogg"
    assert sniff_audio(b"\x00\x00\x00\x18ftypM4A ")[0] == "m4a"
    with pytest.raises(TTSError):
        sniff_audio(b'{"error":"bad"}', "application/json")


def _tts_config(provider: str, **openai_patch) -> Config:
    raw = build_default_config()
    raw["tts"]["provider"] = provider
    if provider == "openai":
        raw["tts"]["openai"].update(
            {"base_url": "https://tts.test/v1", "api_key": "sk-tts", "model": "tts-model", "voice": "longxiaochun", **openai_patch}
        )
    if provider == "gpt_sovits":
        raw["tts"]["gpt_sovits"].update(
            {"base_url": "http://127.0.0.1:9880", "ref_audio_path": "ref/ref.wav", "prompt_text": "参考文本"}
        )
    return Config(raw)


@pytest.mark.asyncio
async def test_openai_tts_request_and_cache(tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"})

    service = TTSService(
        _tts_config("openai", tone_voices={"tender": "longwan"}),
        tmp_path / "audio",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    first = await service.synthesize("你好呀，今天开心吗？", "tender")
    assert first.cached is False
    assert first.cache_path.exists() and first.cache_path.suffix == ".wav"
    second = await service.synthesize("你好呀，今天开心吗？", "tender")
    assert second.cached is True
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == "https://tts.test/v1/audio/speech"
    assert request.headers["authorization"] == "Bearer sk-tts"
    body = json.loads(request.content)
    assert body == {
        "model": "tts-model",
        "input": "你好呀，今天开心吗？",
        "voice": "longwan",
        "response_format": "mp3",
        "speed": 1.0,
    }
    await service.close()


@pytest.mark.asyncio
async def test_openai_tts_error_is_reported(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    service = TTSService(
        _tts_config("openai"),
        tmp_path / "audio",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(TTSError, match="HTTP 401"):
        await service.synthesize("你好")
    await service.close()


@pytest.mark.asyncio
async def test_gpt_sovits_v2_and_legacy_requests(tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = _tts_config("gpt_sovits")
    service = TTSService(cfg, tmp_path / "audio", client=client)
    result = await service.synthesize("早上好呀", "happy")
    assert result.audio.fmt == "wav"
    request = captured[0]
    assert request.method == "POST" and str(request.url) == "http://127.0.0.1:9880/tts"
    body = json.loads(request.content)
    assert body["text"] == "早上好呀"
    assert body["ref_audio_path"] == "ref/ref.wav"
    assert body["prompt_text"] == "参考文本"
    assert body["text_lang"] == "zh" and body["text_split_method"] == "cut5"
    assert body["streaming_mode"] is False and body["media_type"] == "wav"

    legacy_cfg = Config({**cfg.data, "tts": {**cfg.get("tts"), "gpt_sovits": {**cfg.get("tts.gpt_sovits"), "api_version": "legacy", "legacy": {"path": "/api/tts", "refer_wav_path": "old.wav", "prompt_text": "旧参考", "text_language": "zh", "prompt_language": "zh", "cut_punc": ""}}}})
    legacy = TTSService(legacy_cfg, tmp_path / "audio2", client=client)
    await legacy.synthesize("晚上好", "happy")
    request = captured[1]
    assert request.method == "GET" and str(request.url.path) == "/api/tts"
    params = dict(request.url.params)
    assert params["text"] == "晚上好" and params["refer_wav_path"] == "old.wav"
    assert params["prompt_text"] == "旧参考" and params["text_language"] == "zh"
    await client.aclose()


@pytest.mark.asyncio
async def test_gpt_sovits_tone_refs_override(tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"})

    cfg = _tts_config("gpt_sovits")
    cfg_data = cfg.data
    cfg_data["tts"]["gpt_sovits"]["tone_refs"] = {"sad": {"ref_audio_path": "sad.wav", "prompt_text": "难过", "speed_factor": 0.9}}
    service = TTSService(Config(cfg_data), tmp_path / "audio", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await service.synthesize("有点难过", "sad")
    body = json.loads(captured[0].content)
    assert body["ref_audio_path"] == "sad.wav" and body["prompt_text"] == "难过" and body["speed_factor"] == 0.9


def test_gpt_sovits_requires_ref_audio(tmp_path: Path) -> None:
    cfg = _tts_config("gpt_sovits")
    cfg_data = cfg.data
    cfg_data["tts"]["gpt_sovits"]["ref_audio_path"] = ""
    service = TTSService(Config(cfg_data), tmp_path / "audio")
    assert service.is_configured() is False
    with pytest.raises(Exception, match="ref_audio_path"):
        import asyncio
        asyncio.run(service.synthesize("你好"))
