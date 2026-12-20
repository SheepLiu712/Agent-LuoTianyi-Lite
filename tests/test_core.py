from __future__ import annotations

from pathlib import Path

import pytest

from luotianyi.config import Config, ConfigError, ConfigStore, build_default_config, deep_merge
from luotianyi.core.db import Database, SCHEMA_VERSION
from luotianyi.core.events import EventBus
from luotianyi.core.jsonutil import JSONParseError, parse_json, strip_code_fence


def test_default_config_is_valid() -> None:
    cfg = Config()
    assert cfg.get("tts.provider") == "openai"
    assert cfg.get("providers.chat.model")
    assert cfg.masked_snapshot()["_secrets_set"] == []


def test_config_validation_rejects_bad_provider_and_tts() -> None:
    raw = build_default_config()
    raw["tts"]["provider"] = "local-model"
    with pytest.raises(ConfigError):
        Config(raw)
    raw = build_default_config()
    raw["providers"]["chat"]["model"] = ""
    with pytest.raises(ConfigError):
        Config(raw)
    raw = build_default_config()
    raw["world"]["tasks"]["citywalk"]["daily_run_probability"] = 3
    with pytest.raises(ConfigError):
        Config(raw)


def test_provider_inherits_chat_credentials_until_overridden() -> None:
    raw = build_default_config()
    raw["providers"]["chat"]["api_key"] = "chat-key"
    cfg = Config(raw)
    assert cfg.provider("assist")["api_key"] == "chat-key"
    raw["providers"]["assist"]["api_key"] = "own-key"
    cfg = Config(raw)
    assert cfg.provider("assist")["api_key"] == "own-key"
    assert cfg.provider("chat")["api_key"] == "chat-key"


def test_config_store_masks_secrets_and_keeps_them_on_ui_save(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    raw = build_default_config()
    raw["providers"]["chat"]["api_key"] = "sk-chat"
    raw["tts"]["openai"]["api_key"] = "sk-tts"
    raw["world"]["tasks"]["citywalk"]["amap_key"] = "amap"
    cfg = store.save(raw)
    snap = cfg.masked_snapshot()
    assert snap["providers"]["chat"]["api_key"] == ""
    assert snap["tts"]["openai"]["api_key"] == ""
    assert snap["world"]["tasks"]["citywalk"]["amap_key"] == ""
    assert "providers.chat.api_key" in snap["_secrets_set"]
    assert "tts.openai.api_key" in snap["_secrets_set"]

    updated = store.update_from_ui({"providers": {"chat": {"model": "new-model", "api_key": ""}}, "ui": {"font_size": 16}})
    assert updated.get("providers.chat.api_key") == "sk-chat"
    assert updated.get("providers.chat.model") == "new-model"
    assert updated.get("tts.openai.api_key") == "sk-tts"
    assert updated.get("world.tasks.citywalk.amap_key") == "amap"
    assert updated.get("ui.font_size") == 16
    assert tmp_path.joinpath("config.json.bak").exists()
    reloaded = store.load()
    assert reloaded.get("providers.chat.model") == "new-model"

    cleared = store.update_from_ui({}, clear_secrets=["tts.openai.api_key"])
    assert cleared.get("tts.openai.api_key") == ""
    assert cleared.get("providers.chat.api_key") == "sk-chat"


def test_deep_merge_does_not_mutate_inputs() -> None:
    base = {"a": {"b": 1, "c": [1]}}
    patch = {"a": {"b": 2}}
    merged = deep_merge(base, patch)
    assert merged == {"a": {"b": 2, "c": [1]}}
    assert base["a"]["b"] == 1


def test_database_schema_and_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with Database(path) as database:
        version = database.scalar("SELECT value FROM schema_meta WHERE key='schema_version'")
        assert version == str(SCHEMA_VERSION)
        tables = {
            row["name"] for row in database.query("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for expected in {
            "messages",
            "chat_rounds",
            "memory_items",
            "memory_chunks",
            "dynamic_posts",
            "dynamic_comments",
            "world_task_runs",
            "events",
            "media",
        }:
            assert expected in tables
        assert database.scalar("PRAGMA journal_mode").lower() == "wal"
        database.insert(
            "messages",
            {
                "id": "m1",
                "role": "user",
                "content": "你好",
                "created_at": "2026-12-20T00:00:00+00:00",
            },
        )
        assert database.query_one("SELECT * FROM messages WHERE id=?", ("m1",))["content"] == "你好"


def test_database_transaction_rolls_back(tmp_path: Path) -> None:
    with Database(tmp_path / "tx.db") as database:
        with pytest.raises(RuntimeError):
            with database.transaction():
                database.insert(
                    "kv",
                    {"key": "a", "value": "1"},
                )
                raise RuntimeError("rollback")
        assert database.query_one("SELECT * FROM kv WHERE key='a'") is None
        with database.transaction():
            database.insert("kv", {"key": "b", "value": "2"})
        assert database.scalar("SELECT value FROM kv WHERE key='b'") == "2"


@pytest.mark.asyncio
async def test_event_bus_isolates_failing_listener() -> None:
    bus = EventBus()
    seen: list[str] = []

    def bad(_: dict) -> None:
        raise RuntimeError("boom")

    async def good(event: dict) -> None:
        seen.append(event["type"])

    bus.subscribe(bad)
    bus.subscribe(good)
    event = await bus.emit("chat.done", value=1)
    assert event["type"] == "chat.done"
    assert event["value"] == 1
    assert seen == ["chat.done"]


def test_parse_json_allows_code_fence_and_prose() -> None:
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('结果如下：{"ok": true}。') == {"ok": True}
    assert strip_code_fence("```json\n[1,2]\n```") == "[1,2]"
    with pytest.raises(JSONParseError):
        parse_json("not json")

