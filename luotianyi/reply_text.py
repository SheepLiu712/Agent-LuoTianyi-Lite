"""洛天依回复协议：[语气]正文 与独立 <sing/> 控制行。

语气映射、流式解析与文本清洗移植自上游 Agent-LuoTianyi（MIT）：
server/src/agent/skills/cognitive/{_response_parser,_streaming_reply_parser,_text_cleaning}.py
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from .prompts import PromptLibrary, ReplyDraft

DEFAULT_LLM_TONE = "中性"
DEFAULT_TTS_TONE = "normal"
DEFAULT_EXPRESSION = "微笑脸"
DEFAULT_FAILURE_RESPONSE = "[中性]抱歉，我刚刚没能组织好回复，请再说一次吧"

TONE_MODIFIER_PREFIXES = (
    "真的", "真是", "实在", "简直", "非常", "十分", "特别", "格外", "极其", "超级",
    "有点", "有些", "比较", "稍微", "略微", "这么", "那么", "很",
)
TONE_MODIFIER_SUFFIXES = ("的感觉", "的情绪", "的心情", "情绪", "心情", "地", "的", "呢", "啊", "呀")

_PARENTHETICAL_CONTENT_RE = re.compile(r"[\(（][^()（）]*[\)）]")
_ACTION_TAG = re.compile(
    r"\[\s*(?:sing|request[_ ]?song[_ ]?learning|request_learning|singing_decision)\s*\]", re.I
)


def build_sound_content(content: str) -> str:
    """生成 TTS 朗读文本：去掉括号内动作/神态，压缩空格并纠正“咯”误读。"""
    text = content or ""
    previous = None
    while previous != text:
        previous = text
        text = _PARENTHETICAL_CONTENT_RE.sub("", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", text).strip()
    return cleaned.replace("咯", "啰")


def is_action_tag(tag: str) -> bool:
    return _ACTION_TAG.fullmatch(f"[{tag}]") is not None


@dataclass(frozen=True)
class SingingSegment:
    """已验真的演唱唱段，用于校验 <sing/> 协议（字段对应上游 VerifiedSingingSegment）。"""

    song_id: str
    title: str
    segment_name: str
    lyrics: str
    song_lines: tuple[str, ...] = ()
    audio_path: str = ""
    start_ms: int = 0
    end_ms: int = 0


@dataclass(frozen=True)
class SingingCue:
    """模型在回复中通过独立 <sing/> 行触发的演唱信号。"""


class ToneMapper:
    """把模型输出的自由语气标签映射为 (Live2D 表情, TTS 语气)。"""

    def __init__(self, mapping: dict) -> None:
        self.to_tts = {str(k).strip().lower(): str(v).strip() for k, v in mapping.get("llm_tone_to_tts_tone", {}).items()}
        self.to_expr = {
            str(k).strip().lower(): str(v).strip() for k, v in mapping.get("llm_tone_to_l2d_expression", {}).items()
        }
        self.aliases = {str(k).strip().lower(): str(v).strip().lower() for k, v in mapping.get("tone_aliases", {}).items()}

    @staticmethod
    def normalize(label: str) -> str:
        if not label:
            return ""
        text = str(label).strip().lower()
        text = text.strip("[]()（）【】{}'\"“”‘’")
        text = text.strip(" \t\r\n。，、；：！？!?.;:…·~～")
        return "".join(text.split())

    @staticmethod
    def _strip_modifiers(tone: str) -> str:
        stripped = tone
        changed = True
        while stripped and changed:
            changed = False
            for prefix in sorted(TONE_MODIFIER_PREFIXES, key=len, reverse=True):
                if stripped.startswith(prefix):
                    stripped = stripped[len(prefix):]
                    changed = True
                    break
            for suffix in sorted(TONE_MODIFIER_SUFFIXES, key=len, reverse=True):
                if stripped.endswith(suffix):
                    stripped = stripped[: -len(suffix)]
                    changed = True
                    break
        return stripped

    def resolve(self, label: str) -> str:
        normalized = self.normalize(label)
        default_key = DEFAULT_LLM_TONE.lower()
        if not normalized:
            return default_key
        if normalized in self.to_tts:
            return normalized
        alias = self.aliases.get(normalized)
        if alias in self.to_tts:
            return alias
        undecorated = self._strip_modifiers(normalized)
        if undecorated == normalized:
            return default_key
        for key in sorted(self.aliases, key=len, reverse=True):
            if undecorated == key:
                canonical = self.aliases[key]
                return canonical if canonical in self.to_tts else default_key
        return undecorated if undecorated in self.to_tts else default_key

    def map(self, label: str) -> tuple[str, str]:
        resolved = self.resolve(label)
        default_key = DEFAULT_LLM_TONE.lower()
        expression = self.to_expr.get(resolved, self.to_expr.get(default_key, DEFAULT_EXPRESSION))
        tts_tone = self.to_tts.get(resolved, self.to_tts.get(default_key, DEFAULT_TTS_TONE))
        return expression, tts_tone

    def expression_for(self, label: str) -> str:
        return self.map(label)[0]

    def tts_tone_for(self, label: str) -> str:
        return self.map(label)[1]


def make_draft(tone: str, content: str, tone_mapper: ToneMapper) -> ReplyDraft | None:
    text = content.strip()
    if not text:
        return None
    expression, tts_tone = tone_mapper.map(tone.lower().strip())
    return ReplyDraft(content=text, sound_content=build_sound_content(text), tone=tts_tone, expression=expression)


def _normalized(text: str) -> str:
    return "".join(char for char in text.casefold() if char.isalnum())


def _fragments(text: str) -> set[str]:
    return {text[i : i + 5] for i in range(len(text) - 4)}


class _SingingProtocol:
    """只在已验真的演唱轮次允许一个独立控制行，歌词仅用于校验。"""

    def __init__(self, segment: SingingSegment | None) -> None:
        self.required = segment is not None
        self.seen = False
        self.lines: set[str] = set()
        self.fragments: set[str] = set()
        self.prefixes: set[str] = set()
        self.pending: list[tuple[ReplyDraft, int]] = []
        self.tail = ""
        if segment:
            self.lines = {
                _normalized(build_sound_content(line)) for line in (*segment.song_lines, *segment.lyrics.splitlines())
            }
            self.lines.discard("")
            title = _normalized(build_sound_content(segment.title))
            self.lines.discard(title)
            verses = _normalized(build_sound_content("".join(segment.song_lines) or segment.lyrics))
            self.fragments = _fragments(verses) - _fragments(title)
            self.prefixes = {part[:size] for part in self.fragments for size in range(1, 5)}

    def cue(self) -> SingingCue:
        if not self.required or self.seen:
            raise ValueError("未授权或重复的演唱占位符")
        self.seen = True
        return SingingCue()

    def drain(self) -> tuple[ReplyDraft, ...]:
        drafts, self.pending = self.pending, []
        self.tail = ""
        return tuple(item for item, _ in drafts)

    def accept(self, draft: ReplyDraft) -> tuple[ReplyDraft, ...]:
        if not self.required:
            return (draft,)
        text = _normalized(draft.sound_content)
        if re.search(r"唱了\s*《[^》]+》", draft.content):
            raise ValueError("普通文字不得伪造演唱记录")
        combined = self.tail + text
        if text in self.lines or not self.fragments.isdisjoint(_fragments(combined)):
            raise ValueError("演唱回复的普通文字包含歌曲歌词")
        self.tail = next(
            (combined[-n:] for n in range(min(4, len(combined)), 0, -1) if combined[-n:] in self.prefixes), ""
        )
        self.pending.append((draft, len(text)))
        keep = len(self.tail)
        split = len(self.pending)
        while keep > 0:
            split -= 1
            keep -= self.pending[split][1]
        ready, self.pending = self.pending[:split], self.pending[split:]
        return tuple(item for item, _ in ready)


class StreamingReplyParser:
    """按标点和未朗读正文长度增量产出 ReplyDraft；支持独立 <sing/> 控制行。"""

    punctuation = frozenset("，。！？；：、,.!?;:…～~")

    def __init__(self, tone_mapper: ToneMapper, *, segment: SingingSegment | None = None) -> None:
        self._mapper = tone_mapper
        self._singing = _SingingProtocol(segment)
        self._angle = ""
        self._line_start = True
        self._tone = "中性"
        self._sentence_tone = self._tone
        self._text = ""
        self._tag: str | None = None
        self._discard_line = False
        self._parentheses: list[int] = []
        self._discard_parentheses = 0
        self._started = False

    def feed(self, delta: str) -> tuple[ReplyDraft, ...]:
        drafts: list[ReplyDraft] = []
        for char in delta:
            if self._angle or char == "<":
                drafts.extend(self._control(char))
            else:
                drafts.extend(self._ordinary(char))
        return tuple(drafts)

    def _ordinary(self, char: str) -> tuple[ReplyDraft, ...]:
        if char in "\r\n":
            self._line_start = True
        elif not char.isspace():
            self._line_start = False
        return self._character(char)

    def _control(self, char: str) -> tuple[ReplyDraft, ...]:
        self._angle += char
        if char not in "\r\n":
            return ()
        if re.search(r"<\s*/?\s*sing\b", self._angle, re.I):
            if self._angle.strip() != "<sing/>" or not self._line_start or self._tag is not None or self._parentheses:
                raise ValueError("演唱占位符必须独占一行且不带参数")
            self._angle = ""
            return (*self._flush_text(), *self._singing.drain(), self._singing.cue())  # type: ignore[return-value]
        pending, self._angle = self._angle, ""
        out: list[ReplyDraft] = []
        for item in pending:
            out.extend(self._ordinary(item))
        return tuple(out)

    def _character(self, char: str) -> tuple[ReplyDraft, ...]:
        if self._discard_parentheses:
            self._discard_parentheses += int(char in "（(") - int(char in "）)")
            return ()
        if self._discard_line:
            self._discard_line = char not in "\r\n"
            return ()
        if self._tag is not None:
            return self._tag_character(char)
        if char == "[":
            self._tag = ""
            return ()
        if not self._started or char == "`":
            return ()
        if not self._text.strip():
            self._sentence_tone = self._tone
        return self._append_text(char)

    def _append_text(self, char: str) -> tuple[ReplyDraft, ...]:
        if char in "（(":
            self._parentheses.append(len(self._text))
        elif char in "）)" and self._parentheses:
            self._parentheses.pop()
        self._text += char
        if not self._parentheses and char in self.punctuation:
            sound = build_sound_content(self._text)
            if sum(c.isalnum() for c in sound) > 7:
                return self._flush_text()
        return ()

    def _tag_character(self, char: str) -> tuple[ReplyDraft, ...]:
        if self._parentheses and char in "[（()）":
            self._text += f"[{self._tag}"
            self._tag = None
            return self._character(char)
        if char != "]":
            self._tag += char  # type: ignore[operator]
            return ()
        raw, self._tag = self._tag, None
        tag = (raw or "").strip()
        if self._parentheses:
            if is_action_tag(tag):
                self._text = self._text[: self._parentheses.pop()]
                self._discard_parentheses = 1
            else:
                self._text += f"[{raw}]"
            return ()
        if not tag:
            raise ValueError("回复情绪标识符不能为空")
        self._started = True
        if is_action_tag(tag):
            drafts = self._flush_text()
            self._discard_line = True
            return drafts
        drafts = self._flush_text()
        self._tone = tag
        return drafts

    def _flush_text(self) -> tuple[ReplyDraft, ...]:
        text, self._text = self._text.strip(), ""
        if not any(c.isalnum() for c in build_sound_content(text)):
            return ()
        draft = make_draft(self._sentence_tone, text, self._mapper)
        if draft is None:
            return ()
        return self._singing.accept(draft)

    def finish(self) -> tuple[ReplyDraft, ...]:
        tail = self._control("\n") if self._angle else ()
        if self._singing.required and not self._singing.seen:
            raise ValueError("演唱回复缺少演唱占位符")
        if self._tag is not None:
            raise ValueError("回复以未闭合的情绪标识符结束")
        if self._parentheses or self._discard_parentheses:
            raise ValueError("回复以未闭合的动作描述结束")
        if not self._started:
            raise ValueError("回复缺少情绪标识符")
        return (*tail, *self._flush_text(), *self._singing.drain())


def parse_full_reply(text: str, tone_mapper: ToneMapper, *, segment: SingingSegment | None = None) -> tuple[ReplyDraft, ...]:
    """解析一段完整回复（非流式）：与流式共用同一协议，末尾补换行触发控制行。"""
    parser = StreamingReplyParser(tone_mapper, segment=segment)
    drafts = list(parser.feed(text + "\n"))
    drafts.extend(parser.finish())
    return tuple(d for d in drafts if isinstance(d, ReplyDraft))


def render_reply_messages(
    library: PromptLibrary,
    *,
    profile: str,
    user_persona: str,
    preference_context: str,
    extra_knowledge: str,
    conversation_history: str,
    reply_topic: str,
    current_time: str,
    address_instruction: str,
    proactive: bool = False,
    singing_context: str = "",
    singing_required: bool = False,
) -> list[dict[str, str]]:
    template = library.reply_template(profile)
    return template.render(
        user_persona=user_persona or "（暂无画像）",
        preference_context=preference_context,
        extra_knowledge=extra_knowledge or "无",
        conversation_history=conversation_history or "（无）",
        reply_topic=reply_topic,
        current_time=current_time,
        address_instruction=address_instruction,
        proactive=proactive,
        singing_context=singing_context,
        singing_required=singing_required,
    )
