from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


def _provider(base_url: str, model: str, **extra: Any) -> dict[str, Any]:
    return {
        "base_url": base_url,
        "api_key": "",
        "model": model,
        "timeout_seconds": 120,
        **extra,
    }


DASHSCOPE_COMPAT = "https://dashscope.aliyuncs.com/compatible-mode/v1"


def build_default_config() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "providers": {
            "chat": _provider(
                DASHSCOPE_COMPAT,
                "glm-5.2",
                temperature=0.5,
                top_p=0.9,
                max_tokens=8192,
                enable_thinking=False,
                stream_options=False,
                extra_body={},
            ),
            "assist": _provider(
                DASHSCOPE_COMPAT,
                "qwen3.8-flash",
                temperature=0.3,
                top_p=0.9,
                max_tokens=4096,
                enable_thinking=False,
                inherit_from="chat",
            ),
            "embedding": _provider(
                DASHSCOPE_COMPAT,
                "text-embedding-v4",
                dimensions=1024,
                batch_size=16,
                timeout_seconds=20,
                inherit_from="chat",
            ),
            "vision": _provider(
                DASHSCOPE_COMPAT,
                "qwen3-vl-plus",
                temperature=0.3,
                max_tokens=2048,
                extra_body={},
                inherit_from="chat",
            ),
            "audio": _provider(
                DASHSCOPE_COMPAT,
                "qwen3.8-omni-flash",
                format="mp4",
                timeout_seconds=30,
                inherit_from="chat",
            ),
            "realtime": {
                "enabled": True,
                "endpoint": "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
                "api_key": "",
                "model": "qwen3.5-omni-plus-realtime",
                "max_sentence_silence": 500,
                "inherit_from": "chat",
            },
        },
        "tts": {
            "provider": "openai",  # openai | gpt_sovits | none
            "concurrency": 2,
            "auto_play": True,
            "cache_enabled": True,
            "fail_open": True,
            "openai": {
                "base_url": "https://api.openai.com/v1",
                "api_key": "",
                "model": "tts-1",
                "voice": "alloy",
                "response_format": "mp3",
                "speed": 1.0,
                "timeout_seconds": 60,
                "tone_voices": {},
                "extra_body": {},
            },
            "gpt_sovits": {
                "api_version": "v2",  # v2 | legacy
                "base_url": "http://127.0.0.1:9880",
                "timeout_seconds": 120,
                "text_lang": "zh",
                "prompt_lang": "zh",
                "ref_audio_path": "",
                "prompt_text": "",
                "text_split_method": "cut5",
                "media_type": "wav",
                "streaming_mode": False,
                "speed_factor": 1.0,
                "top_k": 5,
                "top_p": 1.0,
                "temperature": 1.0,
                "tone_refs": {},
                "legacy": {
                    "path": "/api/tts",
                    "text_language": "zh",
                    "refer_wav_path": "",
                    "prompt_text": "",
                    "prompt_language": "zh",
                    "cut_punc": "",
                },
            },
        },
        "memory": {
            "enabled": True,
            "recall_enabled": True,
            "embedding_model": "",  # 留空时跟随 providers.embedding.model
            "embedding_dimensions": 1024,
            "embedding_batch_size": 16,
            "recall_pool": 30,
            "max_items": 10,
            "max_tokens": 6000,
            "query_timeout_seconds": 2.5,
            "raw_context_limit": 60,
            "keep_recent": 30,
            "forget_conversation_days": 10,
            "profile_limit": 200,
            "profile_every_rounds": 4,
            "summary_max_chars": 300,
            "chunk_max_chars": 1800,
            "chunk_overlap_chars": 180,
            "embedding_retry_base_seconds": 5,
            "embedding_retry_max_seconds": 300,
            "embedding_max_attempts": 8,
            "maintenance_interval_seconds": 60,
        },
        "conversation": {
            "context_message_limit": 60,
            "reply_profile": "reply_glm_v471",
            "welcome_enabled": True,
            "welcome_messages": [
                "你好呀，我是洛天依～今天过得怎么样？",
                "以后这里就是我们的小天地啦，请多指教哦！",
            ],
            "proactive": {
                "enabled": True,
                "idle_seconds": 60,
                "half_life_seconds": 600,
                "threshold": 0.5,
                "max_per_day": 3,
            },
        },
        "world": {
            "timezone": "Asia/Shanghai",
            "tasks": {
                "bili_dynamic_fetcher": {
                    "enabled": True,
                    "bilibili_uid": "36081646",
                    "cookie_file": "",
                    "data_file": "",
                    "llm_enabled": True,
                    "vlm_enabled": True,
                },
                "dynamic_interaction": {
                    "enabled": True,
                    "reply_post_limit": 10,
                    "reply_comment_limit": 20,
                    "memory_post_limit": 10,
                    "memory_comment_limit": 20,
                },
                "diary": {
                    "enabled": True,
                    "min_daily_messages": 1,
                    "timezone": "Asia/Shanghai",
                },
                "citywalk": {
                    "enabled": True,
                    "daily_run_probability": 0.5,
                    "amap_key": "",
                    "amap_base_url": "https://restapi.amap.com/v3",
                    "timeout_seconds": 20,
                    "connect_timeout_seconds": 5,
                    "max_retries": 3,
                    "retry_backoff_seconds": 0.8,
                    "radius_m": 3000,
                    "offset": 10,
                    "max_stops": 4,
                    "title_prefix": "逛街小洛",
                    "min_stops": 3,
                    "max_stops_hop": 5,
                },
                "song_knowledge": {
                    "enabled": True,
                    "base_url": "https://vcpedia.cn",
                    "use_llm": False,
                    "timeout_seconds": 20,
                },
                "auto_song_learner": {
                    "enabled": True,
                    "resource_dir": "",
                    "credential_file": "",
                    "song_learner_dir": "",
                    "timeout_seconds": 1200,
                    "max_attempts": 3,
                },
                "qq_music_credential_refresh": {
                    "enabled": True,
                    "credential_file": "",
                    "refresh_before_seconds": 86400,
                },
                "expired_event_cleanup": {
                    "enabled": True,
                },
            },
        },
        "singing": {
            "resource_path": "",
            "target_dbfs": -26.48,
            "enable_llm_intent": True,
            "max_planning_catalog": 120,
        },
        "call": {
            "enabled": True,
            "time_limit_seconds": 1800,
            "time_limit_warning_seconds": 30,
            "auto_interrupt": True,
            "summary_enabled": True,
            "opening_enabled": True,
            "idle_prompt_seconds": 8,
            "input_sample_rate": 16000,
            "output_sample_rate": 24000,
            "chunk_ms": 40,
            "reconnect_window_seconds": 3,
        },
        "media": {
            "max_image_bytes": 6291456,
            "max_image_side": 2560,
            "max_audio_bytes": 1048576,
            "max_audio_seconds": 120,
            "voice_retry_count": 2,
            "keep_original_images": True,
        },
        "data": {
            "max_import_bytes": 1073741824,
            "max_expanded_bytes": 2147483648,
            "max_entry_bytes": 67108864,
            "max_entries": 4096,
            "default_export_scope": "all",
        },
        "ui": {
            "theme": "light",  # light | dark | system
            "accent": "blue",
            "font_size": 14,
            "chat_font_size": 15,
            "window_width": 1360,
            "window_height": 880,
            "always_on_top": False,
            "close_to_tray": True,
            "start_minimized": False,
            "live2d_enabled": True,
            "live2d_scale": 1.0,
            "show_timestamps": True,
            "send_key": "enter",  # enter | ctrl+enter
            "auto_play_tts": True,
            "tts_volume": 1.0,
            "tts_speed": 1.0,
            "auto_scroll": True,
            "log_level": "INFO",
        },
        "preferences": {
            "address": "",
            "expression": "",
            "wish": "",
            "agreement": "",
            "review_with_llm": True,
        },
        "proactive": {
            "events_enabled": True,
            "holidays_enabled": True,
        },
    }


SECRET_LEAVES = {"api_key", "amap_key"}


def deep_merge(base: Any, patch: Any) -> Any:
    if isinstance(base, dict) and isinstance(patch, dict):
        merged = copy.deepcopy(base)
        for key, value in patch.items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = deep_merge(merged[key], value)
            else:
                merged[key] = copy.deepcopy(value)
        return merged
    return copy.deepcopy(patch)


def _fmt_path(parts: list[str]) -> str:
    return ".".join(parts)


def iter_secret_paths(data: Any, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    found: list[tuple[str, ...]] = []
    if isinstance(data, dict):
        for key, value in data.items():
            path = prefix + (str(key),)
            if key in SECRET_LEAVES and isinstance(value, str):
                found.append(path)
            elif isinstance(value, dict):
                found.extend(iter_secret_paths(value, path))
    return found


def _get_path(data: dict[str, Any], parts: tuple[str, ...] | list[str]) -> Any:
    node: Any = data
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            raise KeyError(_fmt_path(list(parts)))
        node = node[part]
    return node


def _set_path(data: dict[str, Any], parts: tuple[str, ...] | list[str], value: Any) -> None:
    node = data
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


class Config:
    """配置只读视图 + 简单路径访问。修改通过 ConfigStore.save/update 完成。"""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data = deep_merge(build_default_config(), data or {})
        validate_config(self._data)

    @property
    def data(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def get(self, path: str, default: Any = None) -> Any:
        try:
            return copy.deepcopy(_get_path(self._data, path.split(".")))
        except KeyError:
            return default

    def section(self, path: str) -> dict[str, Any]:
        value = self.get(path, {})
        if not isinstance(value, dict):
            raise ConfigError(f"配置 {path} 必须是对象")
        return value

    def provider(self, name: str) -> dict[str, Any]:
        providers = self._data["providers"]
        if name not in providers:
            raise ConfigError(f"未知模型用途：{name}")
        resolved = copy.deepcopy(providers[name])
        inherit = resolved.pop("inherit_from", None)
        if inherit and inherit in providers:
            parent = providers[inherit]
            for key in ("base_url", "api_key"):
                if not resolved.get(key) and parent.get(key):
                    resolved[key] = parent[key]
        return resolved

    def masked_snapshot(self) -> dict[str, Any]:
        """供 UI 读取：密钥不出本机 Python 进程；只告知是否已设置。"""
        data = copy.deepcopy(self._data)
        secret_paths = iter_secret_paths(data)
        set_paths: list[str] = []
        for parts in secret_paths:
            try:
                value = _get_path(data, parts)
            except KeyError:
                continue
            if value:
                set_paths.append(_fmt_path(list(parts)))
            _set_path(data, parts, "")
        data["_secrets_set"] = sorted(set_paths)
        return data

    def apply_ui_patch(self, patch: dict[str, Any], *, clear_secrets: list[str] | None = None) -> dict[str, Any]:
        """合并设置页提交；空字符串密钥默认保留旧值，显式 clear_secrets 才会清空。"""
        current = self.data
        patch = copy.deepcopy(patch or {})
        patch.pop("_secrets_set", None)
        clear = {p for p in (clear_secrets or []) if isinstance(p, str)}
        for parts in iter_secret_paths(patch):
            path = _fmt_path(list(parts))
            try:
                value = _get_path(patch, parts)
            except KeyError:
                continue
            old = None
            try:
                old = _get_path(current, parts)
            except KeyError:
                pass
            if path in clear:
                _set_path(patch, parts, "")
            elif value in ("", None) and old:
                _set_path(patch, parts, old)
        valid_secret_paths = {_fmt_path(list(p)) for p in iter_secret_paths(current)}
        for path in sorted(clear & valid_secret_paths):
            _set_path(patch, path.split("."), "")
        return deep_merge(current, patch)


def validate_config(data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ConfigError("配置根节点必须是对象")
    providers = data.get("providers")
    if not isinstance(providers, dict):
        raise ConfigError("providers 必须是对象")
    for name in ("chat", "assist", "embedding", "vision", "audio", "realtime"):
        item = providers.get(name)
        if not isinstance(item, dict):
            raise ConfigError(f"缺少 providers.{name}")
        if name != "realtime" and not isinstance(item.get("base_url"), str):
            raise ConfigError(f"providers.{name}.base_url 必须是字符串")
        if not isinstance(item.get("model"), str) or not item.get("model", "").strip():
            raise ConfigError(f"providers.{name}.model 不能为空")
    tts = data.get("tts", {})
    if tts.get("provider") not in {"openai", "gpt_sovits", "none"}:
        raise ConfigError("tts.provider 只能是 openai、gpt_sovits 或 none")
    if not isinstance(tts.get("concurrency", 2), int) or not 1 <= tts.get("concurrency", 2) <= 16:
        raise ConfigError("tts.concurrency 必须在 1..16")
    gsv = tts.get("gpt_sovits", {})
    if gsv.get("api_version") not in {"v2", "legacy"}:
        raise ConfigError("tts.gpt_sovits.api_version 只能是 v2 或 legacy")
    mem = data.get("memory", {})
    if not isinstance(mem.get("embedding_dimensions", 1024), int) or mem.get("embedding_dimensions", 1024) <= 0:
        raise ConfigError("memory.embedding_dimensions 必须为正整数")
    if mem.get("max_items", 10) < 0 or mem.get("max_tokens", 6000) < 0:
        raise ConfigError("memory.max_items/max_tokens 不能为负")
    ui = data.get("ui", {})
    if ui.get("theme") not in {"light", "dark", "system"}:
        raise ConfigError("ui.theme 只能是 light、dark 或 system")
    world = data.get("world", {})
    tasks = world.get("tasks", {})
    if not isinstance(tasks, dict):
        raise ConfigError("world.tasks 必须是对象")
    for key, value in tasks.items():
        if not isinstance(value, dict) or not isinstance(value.get("enabled", True), bool):
            raise ConfigError(f"world.tasks.{key} 必须是对象且 enabled 为布尔值")
    probability = tasks.get("citywalk", {}).get("daily_run_probability", 0.5)
    if not isinstance(probability, (int, float)) or not 0 <= float(probability) <= 1:
        raise ConfigError("world.tasks.citywalk.daily_run_probability 必须在 0..1")


class ConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._config: Config | None = None

    def load(self) -> Config:
        if not self.path.exists():
            self._config = Config()
            return self._config
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"读取配置失败 {self.path}: {exc}") from exc
        self._config = Config(raw if isinstance(raw, dict) else {})
        return self._config

    @property
    def current(self) -> Config:
        if self._config is None:
            return self.load()
        return self._config

    def save(self, data: dict[str, Any]) -> Config:
        config = Config(data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                self.path.with_suffix(".json.bak").write_bytes(self.path.read_bytes())
            except OSError:
                pass
        fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(config.data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        self._config = config
        return config

    def update(self, patch: dict[str, Any]) -> Config:
        return self.save(deep_merge(self.current.data, patch or {}))

    def update_from_ui(self, patch: dict[str, Any], *, clear_secrets: list[str] | None = None) -> Config:
        return self.save(self.current.apply_ui_patch(patch, clear_secrets=clear_secrets))


def load_config_file(path: Path) -> Config:
    return ConfigStore(path).load()
