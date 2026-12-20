#!/usr/bin/env python3
"""构建只读歌曲资料包（catalog.json + knowledge.json + 预裁剪唱段 WAV）。

独立制包工具：只在构建期解码整曲/裁剪/统一音量，运行时只读产物。
用法示例：
  python tools/build_song_pack.py --knowledge-db <knowledge_db.db> \
      --songs-dir <sing_song/luotianyi> --output resources/song_pack
产物目录：catalog.json、knowledge.json、segments/<song_id>/<segment_id>.wav、build_report.json。
未通过校验的歌曲/唱段写入 build_report.json 的具体原因并排除，不进入 catalog。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

PACK_VERSION = 1
MAX_SEGMENT_SECONDS = 300.0
MIN_SEGMENT_SECONDS = 1.0
TARGET_RMS = 0.12
MAX_GAIN = 4.0
MAX_PEAK = 0.95


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _song_id(title: str, used: set[str]) -> str:
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]
    base = f"s_{digest}"
    candidate = base
    n = 1
    while candidate in used:
        n += 1
        candidate = f"{base}_{n}"
    used.add(candidate)
    return candidate


def _load_knowledge(db_path: Path | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if db_path is None:
        return [], {"provided": False, "count": 0}
    if not db_path.is_file():
        raise SystemExit(f"知识库不存在：{db_path}")
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT name, safe_name, singers, introduction, lyrics FROM songs ORDER BY name").fetchall()
    finally:
        conn.close()
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped = 0
    for name, safe_name, singers, introduction, lyrics in rows:
        title = str(name or "").strip()
        if not title or title in seen:
            skipped += 1
            continue
        seen.add(title)
        aliases = []
        safe = str(safe_name or "").strip()
        if safe and safe != title and len(safe) >= 2:
            aliases.append(safe)
        entries.append(
            {
                "name": title,
                "aliases": aliases,
                "singers": str(singers or "").strip(),
                "intro": str(introduction or "").strip(),
                "lyrics": str(lyrics or "").strip(),
            }
        )
    return entries, {"provided": True, "rows": len(rows), "count": len(entries), "skipped": skipped}


def _find_audio(song_dir: Path, title: str) -> Path | None:
    for pattern in (f"{title}.cleaned.mp3", "*.cleaned.mp3", f"{title}.mp3", "*.mp3"):
        matches = sorted(song_dir.glob(pattern))
        for candidate in matches:
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
    return None


def _safe_rel(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.name


def _process_segment(
    *,
    title: str, song_id: str, segment_index: int, raw: dict[str, Any], audio_path: Path,
    out_dir: Path, report: dict[str, Any],
) -> dict[str, Any] | None:
    import numpy as np
    import soundfile as sf

    seg_label = f"{title}#{segment_index}"
    description = str(raw.get("description") or f"段落{segment_index}").strip() or f"段落{segment_index}"
    try:
        start = float(raw.get("start_time"))
        end = float(raw.get("end_time"))
    except (TypeError, ValueError):
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "起止时间不是数字"})
        return None
    if not (math.isfinite(start) and math.isfinite(end)) or start < 0 or end <= start:
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "起止时间非法"})
        return None
    if end - start > MAX_SEGMENT_SECONDS + 0.01 or end - start < MIN_SEGMENT_SECONDS - 0.01:
        report["excluded_segments"].append(
            {"song": title, "segment": seg_label, "reason": f"唱段时长 {end - start:.2f}s 超出允许范围"}
        )
        return None
    lyrics = raw.get("lyrics")
    if not isinstance(lyrics, list) or not lyrics:
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "缺少歌词行"})
        return None
    lines: list[dict[str, Any]] = []
    cursor = start
    seg_start_ms = int(round(start * 1000))
    seg_end_ms = int(round(end * 1000))
    previous_start = seg_start_ms
    for idx, item in enumerate(lyrics):
        if not isinstance(item, dict):
            report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"第 {idx + 1} 行歌词格式非法"})
            return None
        text = str(item.get("content") or "").strip()
        try:
            duration = float(item.get("duration"))
        except (TypeError, ValueError):
            duration = -1.0
        if not text:
            report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"第 {idx + 1} 行歌词为空"})
            return None
        if not math.isfinite(duration) or duration <= 0:
            report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"第 {idx + 1} 行时长非法"})
            return None
        line_start_ms = int(round(cursor * 1000))
        line_end_ms = int(round((cursor + duration) * 1000))
        if line_start_ms < 0 or line_end_ms <= line_start_ms or line_start_ms < previous_start:
            report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"第 {idx + 1} 行时间顺序非法"})
            return None
        if line_end_ms > seg_end_ms:
            report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"第 {idx + 1} 行越过唱段终点"})
            return None
        lines.append({"start_ms": line_start_ms, "end_ms": line_end_ms, "text": text})
        previous_start = line_start_ms
        cursor += duration
    try:
        info = sf.info(str(audio_path))
    except Exception as exc:  # noqa: BLE001
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"音频无法解码（{type(exc).__name__}）"})
        return None
    if start >= info.frames / info.samplerate or end > info.frames / info.samplerate + 0.02:
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "唱段越过音频实际时长"})
        return None
    start_frame = int(round(start * info.samplerate))
    end_frame = min(int(round(end * info.samplerate)), int(info.frames))
    if end_frame - start_frame < int(0.5 * info.samplerate):
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "裁剪后音频过短"})
        return None
    try:
        data, samplerate = sf.read(str(audio_path), start=start_frame, frames=end_frame - start_frame, dtype="float32", always_2d=True)
    except Exception as exc:  # noqa: BLE001
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"裁剪读取失败（{type(exc).__name__}）"})
        return None
    if data.size == 0 or not np.all(np.isfinite(data)):
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "裁剪数据为空或包含非有限值"})
        return None
    rms = float(np.sqrt(np.mean(np.square(data, dtype=np.float64))))
    peak = float(np.max(np.abs(data)))
    if rms <= 1e-6 or peak <= 1e-6:
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "唱段为静音"})
        return None
    gain = min(TARGET_RMS / rms, MAX_GAIN, MAX_PEAK / peak)
    processed = np.clip(data * gain, -MAX_PEAK, MAX_PEAK).astype(np.float32)
    duration_ms = int(round(len(processed) / samplerate * 1000))
    if duration_ms <= 0:
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "裁剪后时长非法"})
        return None
    # 将每行限制在实际裁剪时长内
    final_lines: list[dict[str, Any]] = []
    for line in lines:
        line_start = min(line["start_ms"] - seg_start_ms, duration_ms - 1)
        line_end = min(line["end_ms"] - seg_start_ms, duration_ms)
        if line_start < 0 or line_end <= line_start:
            report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": "歌词行映射到裁剪音频后越界"})
            return None
        final_lines.append({"start_ms": int(line_start), "end_ms": int(line_end), "text": line["text"]})
    segment_id = f"seg{segment_index:02d}"
    rel_path = f"segments/{song_id}/{segment_id}.wav"
    target = out_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        sf.write(str(tmp), processed, samplerate, format="WAV", subtype="PCM_16")
        check = sf.info(str(tmp))
        written_ms = int(round(check.frames / check.samplerate * 1000))
        if abs(written_ms - duration_ms) > 50:
            raise ValueError("写出音频时长与裁剪时长不一致")
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        target.unlink(missing_ok=True)
        report["excluded_segments"].append({"song": title, "segment": seg_label, "reason": f"写出音频失败（{type(exc).__name__}）"})
        return None
    return {
        "segment_id": segment_id,
        "description": description,
        "audio_rel_path": rel_path,
        "duration_ms": duration_ms,
        "sample_rate": int(samplerate),
        "lines": final_lines,
        "source_start_ms": seg_start_ms,
        "source_end_ms": seg_end_ms,
    }


def build(
    *,
    knowledge_db: Path | None,
    songs_dir: Path | None,
    output: Path,
    max_songs: int | None = None,
    song_filter: list[str] | None = None,
) -> dict[str, Any]:
    started = time.time()
    knowledge, knowledge_stats = _load_knowledge(knowledge_db)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="songpack-", dir=str(output.parent)))
    report: dict[str, Any] = {
        "pack_version": PACK_VERSION,
        "knowledge": knowledge_stats,
        "excluded_songs": [],
        "excluded_segments": [],
        "included_songs": 0,
        "included_segments": 0,
        "audio_bytes": 0,
    }
    try:
        songs_out: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        if songs_dir is not None:
            if not songs_dir.is_dir():
                raise SystemExit(f"歌曲目录不存在：{songs_dir}")
            base = songs_dir / "songs" if (songs_dir / "songs").is_dir() else songs_dir
            # 可选别名来自旧 metadata.json（wished_songs 的 unified/safe 名称）
            alias_map: dict[str, set[str]] = {}
            meta_file = songs_dir / "metadata.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    for item in (meta.get("wished_songs") or {}).values():
                        if not isinstance(item, dict):
                            continue
                        title = str(item.get("unified_name") or item.get("safe_name") or "").strip()
                        safe = str(item.get("safe_name") or "").strip()
                        if title and safe and safe != title:
                            alias_map.setdefault(title, set()).add(safe)
                except (OSError, ValueError):
                    pass
            directories = sorted([p for p in base.iterdir() if p.is_dir()], key=lambda p: p.name)
            if song_filter:
                wanted = {s.strip().lower() for s in song_filter if s.strip()}
                directories = [p for p in directories if p.name.lower() in wanted]
            if max_songs is not None:
                directories = directories[: max(0, int(max_songs))]
            for song_dir in directories:
                json_files = sorted(p for p in song_dir.glob("*.json") if p.name != "workflow_status.json")
                song = None
                song_json_path = None
                for candidate in json_files:
                    try:
                        loaded = json.loads(candidate.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if isinstance(loaded, dict) and isinstance(loaded.get("segments"), list):
                        song = loaded
                        song_json_path = candidate
                        break
                if song is None or song_json_path is None:
                    report["excluded_songs"].append({"song": song_dir.name, "reason": "缺少歌曲 JSON 或 segments"})
                    continue
                title = str(song.get("title") or song_dir.name).strip()
                audio = _find_audio(song_dir, title) or _find_audio(song_dir, song_json_path.stem)
                if audio is None:
                    report["excluded_songs"].append({"song": title, "reason": "缺少可解码的音频文件"})
                    continue
                song_id = _song_id(title, used_ids)
                segments: list[dict[str, Any]] = []
                for index, raw in enumerate(song.get("segments") or [], start=1):
                    if not isinstance(raw, dict):
                        report["excluded_segments"].append({"song": title, "segment": f"{title}#{index}", "reason": "唱段结构非法"})
                        continue
                    processed = _process_segment(
                        title=title, song_id=song_id, segment_index=index, raw=raw, audio_path=audio,
                        out_dir=staging, report=report,
                    )
                    if processed is not None:
                        segments.append(processed)
                if not segments:
                    shutil.rmtree(staging / "segments" / song_id, ignore_errors=True)
                    report["excluded_songs"].append({"song": title, "reason": "没有通过校验的唱段"})
                    continue
                # 仅保留产物中实际存在的唱段
                aliases = sorted({a for a in (alias_map.get(title) or set()) if a and a != title})
                if song_dir.name != title and song_dir.name not in aliases:
                    aliases.append(song_dir.name)
                songs_out.append(
                    {
                        "song_id": song_id,
                        "title": title,
                        "aliases": aliases,
                        "emotion_tags": [str(t) for t in (song.get("emotion_tags") or []) if isinstance(t, str)][:8],
                        "version": str(song.get("version") or ""),
                        "segments": segments,
                    }
                )
                report["included_songs"] += 1
                report["included_segments"] += len(segments)
        catalog = {
            "pack_version": PACK_VERSION,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "songs": songs_out,
        }
        _atomic_write_json(staging / "catalog.json", catalog)
        _atomic_write_json(staging / "knowledge.json", knowledge)
        # ---------- 产物核验 ----------
        loaded = json.loads((staging / "catalog.json").read_text(encoding="utf-8"))
        root = staging.resolve()
        checked_segments = 0
        import soundfile as sf

        for song in loaded.get("songs", []):
            for seg in song.get("segments", []):
                rel = str(seg.get("audio_rel_path") or "")
                audio_out = (staging / rel).resolve()
                if root not in audio_out.parents or not audio_out.is_file():
                    raise RuntimeError(f"产物核验失败：缺少音频 {rel}")
                info = sf.info(str(audio_out))
                written_ms = int(round(info.frames / info.samplerate * 1000))
                if abs(written_ms - int(seg.get("duration_ms") or 0)) > 50:
                    raise RuntimeError(f"产物核验失败：时长不符 {rel}")
                last_start = -1
                for line in seg.get("lines", []):
                    start, end = int(line["start_ms"]), int(line["end_ms"])
                    if start < 0 or end <= start or end > written_ms or start < last_start:
                        raise RuntimeError(f"产物核验失败：歌词行越界 {rel}")
                    last_start = start
                checked_segments += 1
                report["audio_bytes"] += audio_out.stat().st_size
        report["catalog_schema"] = "agentluo-song-pack"
        report["checked_segments"] = checked_segments
        report["counts"] = {"songs": len(songs_out), "segments": checked_segments, "knowledge": len(knowledge)}
        report["ok"] = True
        report["built_at"] = catalog["created_at"]
        report["elapsed_s"] = round(time.time() - started, 2)
        _atomic_write_json(staging / "build_report.json", report)
        # 原子替换产物目录
        backup = output.with_name(output.name + ".old-" + str(os.getpid()))
        if output.exists():
            os.replace(output, backup)
        try:
            os.replace(staging, output)
        except Exception:
            if backup.exists() and not output.exists():
                os.replace(backup, output)
            raise
        else:
            shutil.rmtree(backup, ignore_errors=True)
        return report
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 AgentluoChat-Lite 只读歌曲资料包")
    parser.add_argument("--knowledge-db", type=Path, default=None, help="旧项目 knowledge_db.db（songs 表）")
    parser.add_argument("--songs-dir", type=Path, default=None, help="旧项目 sing_song/luotianyi 目录（含 songs/）")
    parser.add_argument("--output", type=Path, required=True, help="输出目录（如 resources/song_pack）")
    parser.add_argument("--max-songs", type=int, default=None, help="仅处理前 N 首（用于抽样/冒烟）")
    parser.add_argument("--song", action="append", default=None, help="仅处理指定目录名（可重复）")
    args = parser.parse_args(argv)
    if args.knowledge_db is None and args.songs_dir is None:
        parser.error("至少提供 --knowledge-db 或 --songs-dir 之一")
    try:
        report = build(
            knowledge_db=args.knowledge_db, songs_dir=args.songs_dir, output=args.output,
            max_songs=args.max_songs, song_filter=args.song,
        )
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"制包失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({k: report[k] for k in ("ok", "counts", "checked_segments", "audio_bytes", "elapsed_s")}, ensure_ascii=False))
    if report["excluded_songs"]:
        print(f"排除歌曲：{len(report['excluded_songs'])}（详见 build_report.json）")
    if report["excluded_segments"]:
        print(f"排除唱段：{len(report['excluded_segments'])}（详见 build_report.json）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
