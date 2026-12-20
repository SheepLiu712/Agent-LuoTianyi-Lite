from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

EventListener = Callable[[dict[str, Any]], Any | Awaitable[Any]]

log = logging.getLogger(__name__)


class EventBus:
    """进程内异步事件总线。监听器异常只记录，不向业务调用方传播。"""

    def __init__(self) -> None:
        self._listeners: list[EventListener] = []
        self._history: list[dict[str, Any]] = []
        self._keep_history = 0

    def subscribe(self, listener: EventListener, *, replay: int = 0) -> Callable[[], None]:
        self._listeners.append(listener)
        self._keep_history = max(self._keep_history, replay)
        if replay > 0 and self._history:
            for event in self._history[-replay:]:
                self._deliver_one(listener, event)
        return lambda: self.unsubscribe(listener)

    def unsubscribe(self, listener: EventListener) -> None:
        try:
            self._listeners.remove(listener)
        except ValueError:
            pass

    async def emit(self, event_type: str, **payload: Any) -> dict[str, Any]:
        from .timeutil import now_iso

        event = {"type": event_type, "at": now_iso(), **payload}
        if self._keep_history:
            self._history.append(event)
            if len(self._history) > max(self._keep_history * 4, 200):
                self._history = self._history[-max(self._keep_history * 2, 100) :]
        for listener in list(self._listeners):
            try:
                result = listener(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001
                log.exception("event listener failed for %s", event_type)
        return event

    @staticmethod
    def _deliver_one(listener: EventListener, event: dict[str, Any]) -> None:
        try:
            result = listener(event)
            if inspect.isawaitable(result):
                # 回放只用于同步桥接监听器；异步监听器需自行拉取历史。
                return
        except Exception:  # noqa: BLE001
            log.exception("event listener replay failed for %s", event.get("type"))

