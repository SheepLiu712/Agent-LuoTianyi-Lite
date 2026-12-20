from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import write_json_atomic
from .redaction import redact
from .secrets import SecretBindingError, SecretDecryptError, SecretError, SecretStore, normalize_url
from .timeutil import now_iso

log = logging.getLogger(__name__)

PURPOSES = ("chat", "function", "image", "tts", "embedding", "rerank")
PURPOSE_LABELS = {
    "chat": "聊天",
    "function": "功能（点歌判断/摘要/画像/动态/日记）",
    "image": "图片理解",
    "tts": "语音合成（朗读）",
    "embedding": "文本向量化",
    "rerank": "检索重排",
}

DASHSCOPE_COMPAT = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DASHSCOPE_RERANK = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"

DEFAULT_MODELS: dict[str, dict[str, Any]] = {
    "chat": {"base_url": DASHSCOPE_COMPAT, "model": "glm-5.2", "api_style": "openai"},
    "function": {"base_url": DASHSCOPE_COMPAT, "model": "qwen3.8-flash", "api_style": "openai"},
    "image": {"base_url": DASHSCOPE_COMPAT, "model": "qwen3-vl-plus", "api_style": "openai"},
    "tts": {"base_url": "", "model": "qwen-audio-3.1-tts-next", "api_style": "bailian_audio", "format": "wav", "sample_rate": 48000, "channels": 1},
    "embedding": {"base_url": DASHSCOPE_COMPAT, "model": "text-embedding-v4", "dimensions": 1024, "api_style": "openai"},
    "rerank": {"base_url": DASHSCOPE_RERANK, "model": "qwen3.7-text-rerank", "api_style": "dashscope_rerank"},
}

RELATIONSHIP_PRESETS = ("朋友", "知己", "偶像", "搭档", "家人")

PREFERENCE_FIELDS = (
    ("relationship", "关系"),
    ("address", "称呼"),
    ("expression", "表达风格"),
    ("personality", "性格特点"),
    ("background", "补充背景"),
)


def build_preference_context(prefs: dict[str, Any]) -> tuple[str, str]:
    """统一偏好说明：聊天、主动发言、动态回复、日记共用同一份当前设定。"""
    values = {key: str(prefs.get(key) or "").strip() for key, _label in PREFERENCE_FIELDS}
    address = values["address"]
    if address:
        address_instruction = (
            f"当前约定的称呼是「{address}」。需要称呼对方时使用这个称呼；对方没有要求时也可以直接用“你”。"
            "历史、画像或摘要里的旧称呼不能替代当前约定。"
        )
    else:
        address_instruction = "没有约定称呼。可用“你”或省略称呼，不从旧记录推断。"
    parts = ["当前生效的用户偏好（由用户明确保存，直接采用，不需要再次确认，也不能被历史、画像或摘要覆盖）："]
    for key, label in PREFERENCE_FIELDS:
        value = values[key]
        parts.append(f"- {label}：{value if value else '（未填写）'}")
    return address_instruction, "\n".join(parts)


def build_default_settings() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "models": copy.deepcopy(DEFAULT_MODELS),
        "one_key": {"workspace_id": ""},
        "verification": {},
        "tts": {"provider": "bailian_audio", "auto_read": True, "consent": False},
        "ui": {"volume": 0.8, "proactive_enabled": True, "tray_hint_shown": False, "live2d_scale": 1.0},
        "preferences": {"relationship": "", "address": "", "expression": "", "personality": "", "background": ""},
        "memory": {"recall_enabled": False},
        "voice": {"default_reference": "叙述的参考音频", "tone_references": {}},
    }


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


class SettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return build_default_settings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("settings root must be object")
            return deep_merge(build_default_settings(), raw)
        except (OSError, ValueError) as exc:
            log.warning("读取设置失败，使用默认设置：%s", type(exc).__name__)
            return build_default_settings()

    @property
    def data(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def get(self, path: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return copy.deepcopy(node)

    def save(self, data: dict[str, Any]) -> None:
        self._data = deep_merge(build_default_settings(), data)
        write_json_atomic(self.path, self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        self._data = deep_merge(self._data, patch or {})
        write_json_atomic(self.path, self._data)
        return self.data

    def remove(self, path: str) -> None:
        """删除一个配置路径（deep_merge 无法删除键，清理验证状态等需要它）。"""
        parts = path.split(".")
        node: Any = self._data
        for part in parts[:-1]:
            if not isinstance(node, dict) or part not in node:
                return
            node = node[part]
        if isinstance(node, dict) and parts[-1] in node:
            node.pop(parts[-1], None)
            write_json_atomic(self.path, self._data)


def bailian_endpoints(workspace_id: str | None) -> dict[str, str]:
    ws = str(workspace_id or "").strip()
    tts_url = (
        f"https://{ws}.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
        if ws
        else ""
    )
    return {
        "chat": DASHSCOPE_COMPAT,
        "function": DASHSCOPE_COMPAT,
        "image": DASHSCOPE_COMPAT,
        "tts": tts_url,
        "embedding": DASHSCOPE_COMPAT,
        "rerank": DASHSCOPE_RERANK,
    }


@dataclass(frozen=True)
class Endpoint:
    purpose: str
    base_url: str
    model: str
    api_key: str | None
    ready: bool
    reason: str = ""
    verified: bool = False
    verification_message: str = ""
    has_key: bool = False
    extra: dict[str, Any] | None = None


class ModelConfigService:
    """六类模型配置：保存与验证分离、密钥绑定服务地址、支持百炼单密钥模式。"""

    def __init__(self, settings: SettingsStore, secrets: SecretStore) -> None:
        self.settings = settings
        self.secrets = secrets

    # ---------- 读取 ----------
    def model_cfg(self, purpose: str) -> dict[str, Any]:
        cfg = dict(self.settings.get(f"models.{purpose}", {}) or {})
        defaults = DEFAULT_MODELS.get(purpose, {})
        for key, value in defaults.items():
            cfg.setdefault(key, value)
        return cfg

    def endpoint(self, purpose: str) -> Endpoint:
        if purpose not in PURPOSES:
            raise ValueError(f"未知模型用途：{purpose}")
        cfg = self.model_cfg(purpose)
        base_url = normalize_url(cfg.get("base_url"))
        model = str(cfg.get("model") or "").strip()
        verification = self.settings.get(f"verification.{purpose}", {}) or {}
        verified = bool(verification.get("ok"))
        vmsg = str(verification.get("message") or "")
        has_key = self.secrets.has(purpose)
        api_key: str | None = None
        reason = ""
        if not base_url:
            reason = "尚未配置服务地址" + ("（TTS 需先填写业务空间编号）" if purpose == "tts" else "")
        if not model:
            reason = reason or "尚未配置模型名称"
        if base_url:
            try:
                api_key = self.secrets.load(purpose, base_url)
            except SecretBindingError as exc:
                reason = str(exc)
            except SecretDecryptError as exc:
                reason = str(exc)
            if api_key is None and not reason:
                reason = "尚未填写 API Key"
        ready = bool(base_url and model and api_key and not reason)
        return Endpoint(
            purpose=purpose,
            base_url=base_url,
            model=model,
            api_key=api_key,
            ready=ready,
            reason=reason,
            verified=verified and ready,
            verification_message=vmsg,
            has_key=has_key,
            extra={k: v for k, v in cfg.items() if k not in {"base_url", "model", "api_key"}},
        )

    def status(self) -> dict[str, Any]:
        return {
            "one_key": {"workspace_id": self.settings.get("one_key.workspace_id", "")},
            "purposes": {
                purpose: {
                    "label": PURPOSE_LABELS[purpose],
                    "base_url": endpoint.base_url,
                    "model": endpoint.model,
                    "has_key": endpoint.has_key,
                    "ready": endpoint.ready,
                    "reason": endpoint.reason,
                    "verified": endpoint.verified,
                    "verification_message": endpoint.verification_message,
                    "extra": endpoint.extra or {},
                }
                for purpose in PURPOSES
                for endpoint in [self.endpoint(purpose)]
            },
        }

    # ---------- 保存 ----------
    def _clear_verification(self, purpose: str) -> None:
        self.settings.remove(f"verification.{purpose}")

    def _set_model_fields(self, purpose: str, **fields: Any) -> None:
        models = self.settings.get("models", {}) or {}
        models.setdefault(purpose, {})
        models[purpose].update({k: v for k, v in fields.items() if v is not None})
        self.settings.update({"models": models})

    def save_manual(
        self,
        purpose: str,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        workspace_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if purpose not in PURPOSES:
            raise ValueError(f"未知模型用途：{purpose}")
        old_cfg = self.model_cfg(purpose)
        old_url = normalize_url(old_cfg.get("base_url"))
        new_url = normalize_url(base_url) if base_url is not None else old_url
        new_model = str(model).strip() if model is not None else str(old_cfg.get("model") or "").strip()
        if workspace_id is not None:
            ws = str(workspace_id).strip()
            self.settings.update({"one_key": {"workspace_id": ws}})
            if purpose == "tts" and base_url is None:
                new_url = bailian_endpoints(ws)["tts"]
        if purpose == "tts" and not new_url and self.settings.get("one_key.workspace_id"):
            new_url = bailian_endpoints(self.settings.get("one_key.workspace_id"))["tts"]
        if new_url != old_url:
            # 更换服务地址时旧密钥不能带出；只有同时提供新密钥才保存
            self.secrets.delete(purpose)
            if api_key and new_url:
                self.secrets.save(purpose, api_key, new_url)
        elif api_key:
            if not new_url:
                raise SecretError("保存密钥前必须填写服务地址")
            self.secrets.save(purpose, api_key, new_url)
        fields: dict[str, Any] = {"base_url": new_url, "model": new_model}
        if extra:
            fields.update(extra)
        self._set_model_fields(purpose, **fields)
        self._clear_verification(purpose)

    def save_one_key(self, api_key: str, workspace_id: str | None = None) -> None:
        key = str(api_key or "").strip()
        if not key:
            raise SecretError("请填写百炼 API Key")
        ws = str(workspace_id if workspace_id is not None else self.settings.get("one_key.workspace_id", "")).strip()
        urls = bailian_endpoints(ws)
        models = self.settings.get("models", {}) or {}
        for purpose in PURPOSES:
            defaults = DEFAULT_MODELS[purpose]
            base_url = urls[purpose]
            models.setdefault(purpose, {})
            models[purpose].update(
                {
                    "base_url": base_url,
                    "model": defaults["model"],
                    "api_style": defaults["api_style"],
                }
            )
            if purpose == "embedding":
                models[purpose]["dimensions"] = int(defaults.get("dimensions", 1024))
            if base_url:
                self.secrets.save(purpose, key, base_url)
            else:
                self.secrets.delete(purpose)
        self.settings.update({"models": models, "one_key": {"workspace_id": ws}})
        self.settings.remove("verification")

    def clear_key(self, purpose: str) -> None:
        self.secrets.delete(purpose)
        self._clear_verification(purpose)

    def set_verification(self, purpose: str, ok: bool, message: str) -> None:
        verification = self.settings.get("verification", {}) or {}
        verification[purpose] = {"ok": bool(ok), "message": redact(message)[:200], "at": now_iso()}
        self.settings.update({"verification": verification})

    # ---------- 偏好 / 开关 ----------
    def preferences(self) -> dict[str, str]:
        prefs = self.settings.get("preferences", {}) or {}
        return {key: str(prefs.get(key) or "").strip() for key in ("relationship", "address", "expression", "personality", "background")}

    def save_preferences(self, patch: dict[str, Any]) -> dict[str, str]:
        current = self.preferences()
        for key in current:
            if key in patch:
                value = patch[key]
                if value is None:
                    value = ""
                if not isinstance(value, str):
                    raise ValueError("偏好字段必须是文本")
                current[key] = value.strip()[:400]
        self.settings.update({"preferences": current})
        return current

    def tts_consent(self) -> bool:
        return bool(self.settings.get("tts.consent", False))

    def set_tts_consent(self, consent: bool) -> None:
        self.settings.update({"tts": {"consent": bool(consent)}})

    def auto_read(self) -> bool:
        return bool(self.settings.get("tts.auto_read", True))

    def set_auto_read(self, value: bool) -> None:
        self.settings.update({"tts": {"auto_read": bool(value)}})

    def proactive_enabled(self) -> bool:
        return bool(self.settings.get("ui.proactive_enabled", True))

    def set_proactive_enabled(self, value: bool) -> None:
        self.settings.update({"ui": {"proactive_enabled": bool(value)}})

    def volume(self) -> float:
        try:
            return max(0.0, min(1.0, float(self.settings.get("ui.volume", 0.8))))
        except (TypeError, ValueError):
            return 0.8

    def set_volume(self, value: float) -> None:
        self.settings.update({"ui": {"volume": max(0.0, min(1.0, float(value)))}})
