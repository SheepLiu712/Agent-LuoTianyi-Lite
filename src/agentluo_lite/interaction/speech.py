"""桌面播放器执行操作前使用的语音互斥规则。"""
from typing import Any, Literal


def replay_action(
    event: dict[str, Any] | None, playing: str, replaying: str, requested: str,
) -> Literal["busy", "stop", "play"]:
    if event and event.get("kind") in {"say", "sing"} and playing == event.get("play_id"):
        return "busy"
    if requested and replaying == requested and playing.startswith("local-"):
        return "stop"
    return "play"
