"""桌面端纯状态视图辅助：历史快照合并与长期回忆状态归一化。"""

from __future__ import annotations

from typing import Any

ORPHAN_INDEX_REASON = "上次索引建立被中断（无活动任务），需要重新确认建立"


def _view_id(view: Any) -> str:
    if not isinstance(view, dict):
        return ""
    return str(view.get("id") or "")


def _seq_of(view: dict[str, Any]) -> int | None:
    seq = view.get("seq")
    if isinstance(seq, bool):
        return None
    if isinstance(seq, int):
        return seq
    try:
        return int(seq)
    except (TypeError, ValueError):
        return None


def _ordered_views(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seqs = [_seq_of(view) for view in views]
    if views and all(seq is not None for seq in seqs):
        indexed = list(enumerate(views))
        indexed.sort(key=lambda item: (seqs[item[0]], item[0]))
        return [view for _, view in indexed]
    return views


def merge_history_snapshot(
    current: list[dict[str, Any]],
    snapshot: list[dict[str, Any]],
    *,
    touched: dict[str, int],
    start_token: int,
) -> list[dict[str, Any]]:
    """合并历史刷新快照：保留请求后事件更新过的消息与新增行，不被旧快照覆盖。"""
    current_list = [view for view in current if _view_id(view)]
    snapshot_list = [view for view in snapshot if _view_id(view)]
    current_by_id = {_view_id(view): view for view in current_list}
    snapshot_ids: set[str] = set()
    merged: list[dict[str, Any]] = []
    for item in snapshot_list:
        mid = _view_id(item)
        if mid in snapshot_ids:
            continue
        snapshot_ids.add(mid)
        if touched.get(mid, 0) > start_token and mid in current_by_id:
            merged.append(dict(current_by_id[mid]))
        else:
            merged.append(dict(item))
    for item in current_list:
        mid = _view_id(item)
        if mid and mid not in snapshot_ids:
            merged.append(dict(item))
    return _ordered_views(merged)


def merge_older_messages(
    current: list[dict[str, Any]],
    older: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把旧一页历史并入当前视图；相同 id 以当前视图为准（事件可能更新过）。"""
    current_list = [view for view in current if _view_id(view)]
    current_ids = {_view_id(view) for view in current_list}
    seen: set[str] = set()
    merged: list[dict[str, Any]] = []
    for item in older:
        mid = _view_id(item)
        if not mid or mid in current_ids or mid in seen:
            continue
        seen.add(mid)
        merged.append(dict(item))
    merged.extend(dict(view) for view in current_list)
    return _ordered_views(merged)


def normalize_memory_state(state: Any) -> dict[str, Any]:
    """把无活动任务的 building 状态归一为可重试的错误状态；其余字段原样保留。"""
    if not isinstance(state, dict):
        return {}
    out = dict(state)
    progress = out.get("progress")
    progress = dict(progress) if isinstance(progress, dict) else {}
    out["progress"] = progress
    current = str(out.get("state") or ("disabled" if not out else ""))
    build_active = out.get("build_active")
    orphan = current == "building" and (
        build_active is False
        or (build_active is None and str(progress.get("status") or "") != "building")
    )
    if orphan:
        reason = str(out.get("reason") or ORPHAN_INDEX_REASON)
        out["state"] = "error"
        out["reason"] = reason
        out["build_active"] = False
        if str(progress.get("status") or "") == "building":
            progress["status"] = "error"
            progress["error"] = str(progress.get("error") or reason)
    return out


def memory_live(state: Any) -> bool:
    """是否有活动索引任务：build_active 优先，仅字段缺失时才回退旧 building 进度。"""
    if not isinstance(state, dict) or not state:
        return False
    if "build_active" in state and state.get("build_active") is not None:
        return bool(state.get("build_active"))
    progress = state.get("progress")
    progress = progress if isinstance(progress, dict) else {}
    current = str(state.get("state") or "")
    return str(progress.get("status") or "") == "building" and current in {"building", ""}
