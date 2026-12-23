from typing import Any

from agentluo_lite.infrastructure.models.config import PREFERENCE_FIELDS


def build_preference_context(prefs: dict[str, Any]) -> tuple[str, str]:
    """统一偏好说明：聊天、主动发言、动态回复、日记共用同一份当前设定。"""
    values = {key: str(prefs.get(key) or "").strip() for key, _label in PREFERENCE_FIELDS}
    address = values["address"]
    if address:
        address_instruction = (
            f"当前约定的称呼是「{address}」。需要称呼对方时使用这个称呼；对方没有要求时也可以直接用“你”。"
            "历史、画像或摘要里的旧称呼不能替代当前约定。"
        )
    else:
        address_instruction = "没有约定称呼。可用“你”或省略称呼，不从旧记录推断。"
    parts = ["当前生效的用户偏好（由用户明确保存，直接采用，不需要再次确认，也不能被历史、画像或摘要覆盖）："]
    for key, label in PREFERENCE_FIELDS:
        value = values[key]
        parts.append(f"- {label}：{value if value else '（未填写）'}")
    return address_instruction, "\n".join(parts)
