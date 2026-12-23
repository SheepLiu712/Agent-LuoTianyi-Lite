from __future__ import annotations

import json
import logging
from typing import Any

from agentluo_lite.character.cognition.prompts import PromptLibrary
from agentluo_lite.character.preferences import build_preference_context
from agentluo_lite.infrastructure.models.client import ModelClient
from agentluo_lite.infrastructure.models.config import ModelConfigService
from agentluo_lite.infrastructure.textutil import strip_code_fence

log = logging.getLogger(__name__)



async def generate_reply(
    kind: str, thread: list[dict[str, Any]], config: ModelConfigService,
    client: ModelClient, prompts: PromptLibrary,
) -> tuple[bool, str]:
    if not thread:
        return False, ""
    target_message = thread[-1]["content"]
    message_list = "\n".join(
        f"{'用户' if m['author_type'] == 'user' else '洛天依'}：{m['content']}" for m in thread
    )
    prefs = config.preferences()
    user_name = prefs.get("address") or "朋友"
    _address_instruction, preference_block = build_preference_context(prefs)
    prompt = prompts.render(
        "dynamic_reply_prompt",
        character_name=prompts.character_name,
        user_name=user_name,
        item_type="dynamic_post" if kind == "post" else "dynamic_comment",
        message_list=message_list,
        target_message=target_message,
        must_reply="false",
        preference_context=preference_block,
    )
    answer = await client.chat(
        "function", [{"role": "user", "content": prompt}], json_mode=True, temperature=0.7, max_tokens=500
    )
    data = json.loads(strip_code_fence(answer))
    if not isinstance(data, dict) or not isinstance(data.get("should_reply"), bool) or not isinstance(data.get("reply"), str):
        raise ValueError("动态回复格式不符合约定")
    should_reply = bool(data["should_reply"])
    reply = data["reply"].strip()
    if should_reply and not reply:
        raise ValueError("需要回复但正文为空")
    if not should_reply:
        return False, ""
    return True, reply
