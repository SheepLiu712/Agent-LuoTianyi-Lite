from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

AREA_TOUCH = {
    "头": ("touch_voice1", "moemoe"),
    "手": ("touch_voice5", "like"),
    "身体": ("touch_voice4", "ease"),
    "腿": ("touch_voice7", "ease"),
}
DEFAULT_TOUCH = ("touch_voice2", "normal")


class TouchService:
    """Live2D 触摸反馈：预制语音 + 表情；已有声音播放时只做视觉反馈。"""

    def __init__(self, resources_dir: Path) -> None:
        self.resources = Path(resources_dir)
        self.speech_dir = self.resources / "prepared_speech"
        self._audio: dict[str, Path] = {}
        for path in self.speech_dir.glob("touch_voice*.wav"):
            self._audio[path.stem] = path

    def react(self, area: str) -> dict[str, Any]:
        name, expression = AREA_TOUCH.get(area, DEFAULT_TOUCH)
        audio = self._audio.get(name) or next(iter(self._audio.values()), None)
        return {
            "area": area or "default",
            "expression": expression,
            "audio_path": str(audio) if audio is not None else "",
        }

