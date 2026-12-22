from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest


def _write_tone(path: Path, *, seconds: float, rate: int = 8000, amplitude: float = 0.2) -> None:
    import numpy as np
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(rate * seconds), dtype="float64") / rate
    samples = (amplitude * np.sin(2 * np.pi * 330 * t)).astype("float32")
    sf.write(str(path), samples, rate, format="WAV")


def _segment(*, description: str = "有效段", start: float = 1.0, end: float = 3.0, duration: float = 2.0, content: str = "一二") -> dict[str, Any]:
    return {
        "description": description,
        "start_time": start,
        "end_time": end,
        "lyrics": [{"duration": duration, "content": content}],
    }


def _write_song(
    root: Path,
    dir_name: str,
    title: str,
    *,
    segments: list[Any] | None = None,
    audio_name: str = "song.cleaned.mp3",
    audio_seconds: float | None = 4.0,
    amplitude: float = 0.2,
    emotion_tags: list[Any] | None = None,
    version: Any = None,
) -> Path:
    song_dir = root / "songs" / dir_name
    song_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "title": title,
        "segments": segments if segments is not None else [_segment()],
    }
    if emotion_tags is not None:
        payload["emotion_tags"] = emotion_tags
    if version is not None:
        payload["version"] = version
    (song_dir / f"{dir_name}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    if audio_seconds is not None:
        _write_tone(song_dir / audio_name, seconds=audio_seconds, amplitude=amplitude)
    return song_dir


def _write_knowledge_db(path: Path) -> Path:
    rows = [
        ("u1", "A歌", "alias_a", "p", "歌手A", " 简介A ", " 歌词A "),
        ("u2", "A歌", "other", "p", "重复", "重复", "重复"),
        ("u3", "B歌", "x", "p", "歌手B", "简介B", "歌词B"),
        ("u4", "星星测试", "星星测试", "p", "洛天依", "测试简介", "第一句第二句"),
        ("u5", "   ", "safe", "p", "", "", ""),
    ]
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE songs (uuid TEXT, name TEXT, safe_name TEXT, uploader TEXT, singers TEXT, introduction TEXT, lyrics TEXT)"
        )
        conn.executemany("INSERT INTO songs VALUES (?,?,?,?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def test_build_pack_preserves_catalog_counts_exclusions_and_audio_contract(tmp_path: Path) -> None:
    import soundfile as sf

    import tools.build_song_pack as builder

    src = tmp_path / "src"
    star_segments: list[Any] = [
        {
            "description": "有效段",
            "start_time": 1.0,
            "end_time": 4.0,
            "lyrics": [{"duration": 1.0, "content": "第一句"}, {"duration": 1.5, "content": "第二句"}],
        },
        "坏结构",
        {"start_time": "abc", "end_time": 4.0, "lyrics": [{"duration": 1.0, "content": "x"}]},
        {"start_time": 4.0, "end_time": 4.0, "lyrics": [{"duration": 1.0, "content": "x"}]},
        {"start_time": 2.0, "end_time": 2.5, "lyrics": [{"duration": 0.5, "content": "x"}]},
        {"start_time": 1.0, "end_time": 2.0, "lyrics": []},
        {"start_time": 1.0, "end_time": 2.0, "lyrics": ["坏"]},
        {"start_time": 1.0, "end_time": 2.0, "lyrics": [{"duration": 1.0, "content": "   "}]},
        {"start_time": 1.0, "end_time": 2.0, "lyrics": [{"duration": "x", "content": "句"}]},
        {"start_time": 1.0, "end_time": 2.0, "lyrics": [{"duration": 1.5, "content": "越界"}]},
        {"start_time": 5.0, "end_time": 7.0, "lyrics": [{"duration": 1.0, "content": "越界"}]},
    ]
    _write_song(
        src,
        "星星测试",
        "星星测试",
        segments=star_segments,
        audio_name="星星测试.cleaned.mp3",
        audio_seconds=6.0,
    )
    _write_song(src, "静音", "静音歌", audio_seconds=4.0, amplitude=0.0)
    (src / "songs" / "缺JSON").mkdir(parents=True)
    _write_song(src, "缺音频", "缺音频歌", audio_seconds=None)
    kdb = _write_knowledge_db(tmp_path / "knowledge.db")
    out = tmp_path / "resources" / "song_pack"

    report = builder.build(knowledge_db=kdb, songs_dir=src, output=out)

    assert report["ok"] is True
    assert report["pack_version"] == 1 and report["catalog_schema"] == "agentluo-song-pack"
    assert report["included_songs"] == 1 and report["included_segments"] == 1
    assert report["checked_segments"] == 1
    assert report["counts"] == {"songs": 1, "segments": 1, "knowledge": 3}
    assert report["knowledge"] == {"provided": True, "rows": 5, "count": 3, "skipped": 2}
    assert report["excluded_songs"] == [
        {"song": "缺JSON", "reason": "缺少歌曲 JSON 或 segments"},
        {"song": "缺音频歌", "reason": "缺少可解码的音频文件"},
        {"song": "静音歌", "reason": "没有通过校验的唱段"},
    ]
    assert report["excluded_segments"] == [
        {"song": "星星测试", "segment": "星星测试#2", "reason": "唱段结构非法"},
        {"song": "星星测试", "segment": "星星测试#3", "reason": "起止时间不是数字"},
        {"song": "星星测试", "segment": "星星测试#4", "reason": "起止时间非法"},
        {"song": "星星测试", "segment": "星星测试#5", "reason": "唱段时长 0.50s 超出允许范围"},
        {"song": "星星测试", "segment": "星星测试#6", "reason": "缺少歌词行"},
        {"song": "星星测试", "segment": "星星测试#7", "reason": "第 1 行歌词格式非法"},
        {"song": "星星测试", "segment": "星星测试#8", "reason": "第 1 行歌词为空"},
        {"song": "星星测试", "segment": "星星测试#9", "reason": "第 1 行时长非法"},
        {"song": "星星测试", "segment": "星星测试#10", "reason": "第 1 行越过唱段终点"},
        {"song": "星星测试", "segment": "星星测试#11", "reason": "唱段越过音频实际时长"},
        {"song": "静音歌", "segment": "静音歌#1", "reason": "唱段为静音"},
    ]

    catalog = json.loads((out / "catalog.json").read_text(encoding="utf-8"))
    assert list(catalog) == ["pack_version", "created_at", "songs"]
    assert catalog["pack_version"] == 1 and len(catalog["songs"]) == 1
    song = catalog["songs"][0]
    assert list(song) == ["song_id", "title", "aliases", "emotion_tags", "version", "segments"]
    assert song["title"] == "星星测试" and song["aliases"] == [] and song["emotion_tags"] == [] and song["version"] == ""
    assert len(song["segments"]) == 1
    seg = song["segments"][0]
    assert list(seg) == [
        "segment_id", "description", "audio_rel_path", "duration_ms", "sample_rate", "lines", "source_start_ms", "source_end_ms",
    ]
    assert seg["segment_id"] == "seg01" and seg["description"] == "有效段"
    assert seg["audio_rel_path"] == f"segments/{song['song_id']}/seg01.wav"
    assert seg["duration_ms"] == 3000 and seg["sample_rate"] == 8000
    assert seg["lines"] == [
        {"start_ms": 0, "end_ms": 1000, "text": "第一句"},
        {"start_ms": 1000, "end_ms": 2500, "text": "第二句"},
    ]
    assert seg["source_start_ms"] == 1000 and seg["source_end_ms"] == 4000
    audio_path = out / seg["audio_rel_path"]
    info = sf.info(str(audio_path))
    assert abs(info.frames / info.samplerate - 3.0) < 0.05
    assert report["audio_bytes"] == audio_path.stat().st_size
    import numpy as np

    data, rate = sf.read(str(audio_path), dtype="float32", always_2d=True)
    assert rate == 8000 and len(data) == info.frames
    rms = float(np.sqrt(np.mean(np.square(data, dtype=np.float64))))
    peak = float(np.max(np.abs(data)))
    assert abs(rms - builder.TARGET_RMS) < 0.005
    assert peak <= builder.MAX_PEAK + 1e-6
    assert np.all(np.isfinite(data))
    assert not list(out.rglob("*.tmp"))
    assert [p.name for p in (out / "segments").iterdir() if p.is_dir()] == [song["song_id"]]

    knowledge = json.loads((out / "knowledge.json").read_text(encoding="utf-8"))
    assert [entry["name"] for entry in knowledge] == ["A歌", "B歌", "星星测试"]
    assert knowledge[0] == {
        "name": "A歌", "aliases": ["alias_a"], "singers": "歌手A", "intro": "简介A", "lyrics": "歌词A",
    }
    assert knowledge[1]["aliases"] == [] and knowledge[2]["intro"] == "测试简介"
    saved_report = json.loads((out / "build_report.json").read_text(encoding="utf-8"))
    assert saved_report == report
    assert str(tmp_path) not in (out / "catalog.json").read_text(encoding="utf-8")
    assert not list(out.parent.glob("songpack-*"))
    assert not list(out.parent.glob(f"{out.name}.old-*"))


def test_build_pack_filter_max_songs_and_aliases(tmp_path: Path) -> None:
    import tools.build_song_pack as builder

    src = tmp_path / "src"
    _write_song(src, "A_song", "A歌")
    _write_song(
        src,
        "B_song",
        "B歌",
        emotion_tags=["开心", 123, "温柔", "a", "b", "c", "d", "e", "f", "g"],
        version="v2",
    )
    _write_song(src, "C_song", "C_song")
    metadata = {
        "wished_songs": {
            "id1": {"unified_name": "A歌", "safe_name": "a_alias_two"},
            "id2": {"unified_name": "A歌", "safe_name": "a_alias_one"},
            "id3": {"unified_name": "A歌", "safe_name": "A歌"},
            "id4": {"unified_name": "B歌", "safe_name": "B歌"},
            "id5": "invalid-entry",
            "id6": {"unified_name": "", "safe_name": "nope"},
        }
    }
    (src / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")

    filtered = builder.build(
        knowledge_db=None,
        songs_dir=src,
        output=tmp_path / "out_filtered",
        song_filter=["  a_song  ", "", "C_song"],
        max_songs=1,
    )
    assert filtered["ok"] is True and filtered["included_songs"] == 1 and filtered["counts"] == {"songs": 1, "segments": 1, "knowledge": 0}
    assert filtered["knowledge"] == {"provided": False, "count": 0}
    assert filtered["excluded_songs"] == [] and filtered["excluded_segments"] == []
    filtered_catalog = json.loads((tmp_path / "out_filtered" / "catalog.json").read_text(encoding="utf-8"))
    assert [song["title"] for song in filtered_catalog["songs"]] == ["A歌"]
    assert filtered_catalog["songs"][0]["aliases"] == ["a_alias_one", "a_alias_two", "A_song"]
    assert json.loads((tmp_path / "out_filtered" / "knowledge.json").read_text(encoding="utf-8")) == []

    by_filter = builder.build(
        knowledge_db=None,
        songs_dir=src,
        output=tmp_path / "out_b",
        song_filter=["B_SONG"],
    )
    b_catalog = json.loads((tmp_path / "out_b" / "catalog.json").read_text(encoding="utf-8"))
    assert by_filter["included_songs"] == 1
    assert [song["title"] for song in b_catalog["songs"]] == ["B歌"]
    b_song = b_catalog["songs"][0]
    assert b_song["aliases"] == ["B_song"]
    assert b_song["emotion_tags"] == ["开心", "温柔", "a", "b", "c", "d", "e", "f"]
    assert b_song["version"] == "v2"

    all_report = builder.build(knowledge_db=None, songs_dir=src, output=tmp_path / "out_all")
    all_catalog = json.loads((tmp_path / "out_all" / "catalog.json").read_text(encoding="utf-8"))
    assert all_report["included_songs"] == 3 and all_report["included_segments"] == 3
    assert [song["title"] for song in all_catalog["songs"]] == ["A歌", "B歌", "C_song"]
    assert [song["aliases"] for song in all_catalog["songs"]] == [
        ["a_alias_one", "a_alias_two", "A_song"],
        ["B_song"],
        [],
    ]


def _fail_staging_publish(monkeypatch, builder, output: Path) -> None:
    real_replace = builder.os.replace

    def flaky_replace(src, dst):
        if Path(dst) == output and Path(src).name.startswith("songpack-"):
            raise OSError("injected publish failure")
        return real_replace(src, dst)

    monkeypatch.setattr(builder.os, "replace", flaky_replace)


def test_failed_publish_restores_previous_output_and_cleans_staging(tmp_path: Path, monkeypatch) -> None:
    import tools.build_song_pack as builder

    src = tmp_path / "src"
    _write_song(src, "A_song", "A歌")
    output = tmp_path / "pack"
    output.mkdir()
    (output / "catalog.json").write_text("old-catalog", encoding="utf-8")
    (output / "marker.txt").write_text("keep", encoding="utf-8")
    _fail_staging_publish(monkeypatch, builder, output)

    with pytest.raises(OSError, match="injected publish failure"):
        builder.build(knowledge_db=None, songs_dir=src, output=output)

    assert (output / "catalog.json").read_text(encoding="utf-8") == "old-catalog"
    assert (output / "marker.txt").read_text(encoding="utf-8") == "keep"
    assert not (output / "segments").exists()
    assert not list(tmp_path.glob("songpack-*"))
    assert not list(tmp_path.glob("pack.old-*"))


def test_failed_first_publish_leaves_no_output_and_cleans_staging(tmp_path: Path, monkeypatch) -> None:
    import tools.build_song_pack as builder

    src = tmp_path / "src"
    _write_song(src, "A_song", "A歌")
    output = tmp_path / "fresh"
    _fail_staging_publish(monkeypatch, builder, output)

    with pytest.raises(OSError, match="injected publish failure"):
        builder.build(knowledge_db=None, songs_dir=src, output=output)

    assert not output.exists()
    assert not list(tmp_path.glob("songpack-*"))
    assert not list(tmp_path.glob("fresh.old-*"))


def test_main_reports_counts_and_exclusion_messages(tmp_path: Path, capsys) -> None:
    import tools.build_song_pack as builder

    src = tmp_path / "src"
    _write_song(
        src,
        "A_song",
        "A歌",
        segments=[
            _segment(description="有效段"),
            {"start_time": 1.0, "end_time": 2.0, "lyrics": []},
        ],
    )
    (src / "songs" / "缺JSON").mkdir(parents=True)
    output = tmp_path / "pack"

    code = builder.main(["--songs-dir", str(src), "--output", str(output)])

    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    summary = json.loads(lines[0])
    assert list(summary) == ["ok", "counts", "checked_segments", "audio_bytes", "elapsed_s"]
    assert summary["ok"] is True and summary["counts"] == {"songs": 1, "segments": 1, "knowledge": 0}
    assert lines[1:] == ["排除歌曲：1（详见 build_report.json）", "排除唱段：1（详见 build_report.json）"]

    with pytest.raises(SystemExit) as exc_info:
        builder.main(["--output", str(tmp_path / "missing")])
    assert exc_info.value.code == 2
    assert "至少提供 --knowledge-db 或 --songs-dir 之一" in capsys.readouterr().err
