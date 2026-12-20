from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, StrictUndefined, TemplateError, meta


class PromptError(ValueError):
    pass


@dataclass(frozen=True)
class ReplyDraft:
    content: str
    sound_content: str
    tone: str
    expression: str


class MessagePromptTemplate:
    """按声明顺序渲染消息，静态原文不经过模板引擎（移植自上游 MIT 实现）。"""

    def __init__(self, name: str, messages: list, version: str = "") -> None:
        if not isinstance(messages, list) or not messages:
            raise PromptError(f"{name}.messages 必须为非空数组")
        self.name = name
        self.version = version
        self.messages = messages
        env = Environment(undefined=StrictUndefined)
        variables: set[str] = set()
        self.parts: list[tuple[str, Any]] = []
        for index, item in enumerate(messages):
            path = f"{name}.messages[{index}]"
            if not isinstance(item, dict) or item.get("role") not in ("system", "user", "assistant"):
                raise PromptError(f"{path} 角色无效")
            self.parts.append((item["role"], self._compile(item, path, env, variables)))
        self.var_list = sorted(variables)

    @staticmethod
    def _compile(item: dict, path: str, env: Environment, variables: set[str]) -> Any:
        if set(item) == {"role", "content"} and isinstance(item["content"], str) and item["content"]:
            return item["content"]
        if set(item) != {"role", "template"}:
            raise PromptError(f"{path} 须提供唯一的 content 或 template")
        source = item["template"]
        if isinstance(source, list) and all(isinstance(line, str) for line in source):
            source = "\n".join(source)
        if not isinstance(source, str) or not source:
            raise PromptError(f"{path} 模板无效")
        try:
            variables.update(meta.find_undeclared_variables(env.parse(source)))
            return env.from_string(source)
        except TemplateError as exc:
            raise PromptError(f"{path} 编译失败: {exc}") from exc

    def render(self, **kwargs: Any) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for index, (role, part) in enumerate(self.parts):
            try:
                content = part if isinstance(part, str) else part.render(**kwargs)
            except TemplateError as exc:
                raise PromptError(f"{self.name}.messages[{index}] 渲染失败: {exc}") from exc
            result.append({"role": role, "content": content})
        return result

    def get_variables(self) -> list[str]:
        return self.var_list.copy()


class PromptLibrary:
    """加载 assets 下的提示词、人设与语气映射。"""

    def __init__(self, assets_dir: Path) -> None:
        self.assets_dir = Path(assets_dir)
        self.prompts_dir = self.assets_dir / "prompts"
        self.persona_dir = self.assets_dir / "persona"
        self._cache: dict[str, Any] = {}
        self.character_name = "洛天依"
        self.character_persona = ""
        self.speaking_style = ""
        self.tone_mapping: dict[str, Any] = {}
        self._load_persona()
        self._load_tones()

    def _load_persona(self) -> None:
        path = self.persona_dir / "persona.json"
        if not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        self.character_name = str(data.get("character_name") or "洛天依")
        persona = data.get("character_persona") or []
        style = data.get("speaking_style") or []
        self.character_persona = "".join(persona) if isinstance(persona, list) else str(persona)
        self.speaking_style = "".join(style) if isinstance(style, list) else str(style)

    def _load_tones(self) -> None:
        path = self.persona_dir / "llm_tones_mapping.json"
        if path.is_file():
            self.tone_mapping = json.loads(path.read_text(encoding="utf-8"))

    def prompt(self, name: str) -> dict[str, Any]:
        if name in self._cache:
            return self._cache[name]
        path = self.prompts_dir / f"{name}.json"
        if not path.is_file():
            raise PromptError(f"提示词不存在：{name}")
        data = json.loads(path.read_text(encoding="utf-8"))
        self._cache[name] = data
        return data

    def template_text(self, name: str) -> str:
        data = self.prompt(name)
        template = data.get("template")
        if isinstance(template, str):
            return template
        if isinstance(template, list):
            return "\n".join(str(item) for item in template)
        if isinstance(data.get("prompt"), str):
            return data["prompt"]
        raise PromptError(f"提示词 {name} 没有可渲染的模板")

    def render(self, name: str, **values: Any) -> str:
        env = Environment(undefined=StrictUndefined)
        try:
            source = env.from_string(self.template_text(name))
            return source.render(**values)
        except TemplateError as exc:
            raise PromptError(f"提示词 {name} 渲染失败: {exc}") from exc

    def template_variables(self, name: str) -> list[str]:
        env = Environment(undefined=StrictUndefined)
        return sorted(meta.find_undeclared_variables(env.parse(self.template_text(name))))

    def reply_template(self, profile: str) -> MessagePromptTemplate:
        key = f"reply:{profile}"
        if key not in self._cache:
            data = self.prompt(profile)
            self._cache[key] = MessagePromptTemplate(profile, data.get("messages", []), str(data.get("version", "")))
        return self._cache[key]

    def manifest(self) -> dict[str, Any]:
        names = sorted(path.stem for path in self.prompts_dir.glob("*.json"))
        return {
            "character_name": self.character_name,
            "tone_labels": sorted(self.tone_mapping.get("llm_tone_to_tts_tone", {}).keys()),
            "prompts": names,
        }

