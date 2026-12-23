from __future__ import annotations

from pathlib import Path
from typing import Any

from agentluo_lite.infrastructure.lifecycle import (
    run_settled,
)
from agentluo_lite.infrastructure.storage.archive import (
    ArchiveError,
    inspect_lite_backup,
    inspect_upstream_v2,
)
from agentluo_lite.infrastructure.storage.chat_db import ChatDB


async def inspect_archive(kind: str, path: str, db: ChatDB) -> dict[str, Any]:
    """预览和提交均检查档案导入资格，并从磁盘重新读取归档。"""
    if kind == "upstream":
        if not db.import_available() or db.has_personal_data():
            raise ArchiveError("当前档案已有个人交互或已导入/恢复过档案，不能再次导入原项目数据")
        loaded = await run_settled(inspect_upstream_v2, Path(path))
    elif kind == "lite":
        loaded = await run_settled(inspect_lite_backup, Path(path))
    else:
        raise ArchiveError("未知的导入类型")
    return loaded
