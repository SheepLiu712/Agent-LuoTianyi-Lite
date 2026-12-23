from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentluo_lite.infrastructure.events import EventBus


@dataclass
class ProfileCache:
    """当前档案的朗读缓存，清理完成后通知界面刷新占用量。"""

    root: Path
    events: EventBus

    def cache_size(self) -> int:
        root = self.root
        if not root.is_dir():
            return 0
        return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())

    async def clear_cache(self) -> dict[str, Any]:
        root = self.root
        freed = self.cache_size()
        if root.is_dir():
            for child in root.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    try:
                        child.unlink()
                    except OSError:
                        pass
        await self.events.emit("cache.cleared", freed=freed)
        return {"freed": freed}
