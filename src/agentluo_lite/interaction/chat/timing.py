"""输入合批和主动发言共用的时钟策略，时间单位为秒。"""
import math

WAIT_AFTER_INPUT = 1.0
WAIT_AFTER_TYPING = 10.0
MAX_PICKER_WAIT = 60.0
PROACTIVE_IDLE = 30.0
PROACTIVE_HALF_LIFE = 60.0
PROACTIVE_THRESHOLD = 0.5


def input_deadline(last_input: float | None, typing: float | None, picker: float | None) -> float | None:
    deadlines = [
        start + delay for start, delay in (
            (last_input, WAIT_AFTER_INPUT), (typing, WAIT_AFTER_TYPING), (picker, MAX_PICKER_WAIT)
        ) if start is not None
    ]
    return max(deadlines, default=None)


def proactive_delay(elapsed: float) -> float:
    if elapsed < PROACTIVE_IDLE:
        return PROACTIVE_IDLE - elapsed
    heat = 0.5 ** ((elapsed - PROACTIVE_IDLE) / PROACTIVE_HALF_LIFE)
    if heat <= PROACTIVE_THRESHOLD:
        return 0.0
    return max(0.05, PROACTIVE_HALF_LIFE * math.log2(heat / PROACTIVE_THRESHOLD))
