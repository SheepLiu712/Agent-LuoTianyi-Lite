from __future__ import annotations

import json
from pathlib import Path
from random import choice
from typing import Any


class TouchService:
    """按随包清单随机选择配套的触摸语音和表情，与触摸部位无关。"""

    def __init__(self, resources_dir: Path) -> None:
        folder = Path(resources_dir) / "prepared_speech"
        entries = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self._reactions = [
            (folder / item["audio_path"], item["expression"])
            for item in entries if item["name"].startswith("touch_voice")
        ]
        if not self._reactions:
            raise ValueError("触摸语音清单为空")

    def react(self, area: str) -> dict[str, Any]:
        path, expression = choice(self._reactions)
        return {
            "area": area or "default",
            "expression": expression,
            "audio_path": str(path) if path.is_file() else "",
        }
