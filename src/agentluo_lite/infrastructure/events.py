from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

EventListener = Callable[[dict[str, Any]], Any | Awaitable[Any]]

log = logging.getLogger(__name__)


class EventBus:
    """进程内异步事件总线；监听器异常只记录，不向业务调用方传播。"""

    def __init__(self) -> None:
        self._listeners: list[EventListener] = []

    def scoped(self, version: str) -> EventBus:
        bus = EventBus()

        async def forward(event):
            await self.emit(event["type"], **{k: v for k, v in event.items() if k not in {"type", "profile_version"}},
                            profile_version=version)

        bus.subscribe(forward)
        return bus

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self.unsubscribe(listener)

    def unsubscribe(self, listener: EventListener) -> None:
        try:
            self._listeners.remove(listener)
        except ValueError:
            pass

    async def emit(self, event_type: str, **payload: Any) -> dict[str, Any]:
        from agentluo_lite.infrastructure.timeutil import now_iso

        event = {"type": event_type, "at": now_iso(), **payload}
        for listener in list(self._listeners):
            try:
                result = listener(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001
                log.exception("事件监听器失败：%s", event_type)
        return event

