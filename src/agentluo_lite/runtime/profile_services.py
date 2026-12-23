"""单个本地档案的候选服务图：装配与安装分离，便于切换前完成校验。"""

from __future__ import annotations

from dataclasses import dataclass

from agentluo_lite.character.life.diary import DiaryService
from agentluo_lite.character.memory.maintenance import MaintenanceService
from agentluo_lite.character.memory.service import MemoryService
from agentluo_lite.character.skills.singing import SingingService
from agentluo_lite.infrastructure.models.client import ModelClient
from agentluo_lite.infrastructure.models.config import ModelConfigService, SettingsStore
from agentluo_lite.infrastructure.platform.paths import ProfilePaths
from agentluo_lite.infrastructure.storage.chat_db import ChatDB
from agentluo_lite.infrastructure.storage.media import MediaStore
from agentluo_lite.infrastructure.storage.memory_db import MemoryDB
from agentluo_lite.interaction.chat.service import ChatService
from agentluo_lite.interaction.social.moments import MomentsService
from agentluo_lite.interaction.social.runner import DynamicInteractionRunner


@dataclass
class ProfileServices:
    profile: ProfilePaths
    settings_store: SettingsStore
    config: ModelConfigService
    chat_db: ChatDB
    memory_db: MemoryDB
    client: ModelClient
    memory: MemoryService
    maintenance: MaintenanceService
    media: MediaStore
    singing: SingingService
    moments: MomentsService
    chat: ChatService
    dynamic: DynamicInteractionRunner
    diary: DiaryService
