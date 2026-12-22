"""单个本地档案的候选服务图：装配与安装分离，便于切换前完成校验。"""

from __future__ import annotations

from dataclasses import dataclass

from .chat import ChatService
from .maintenance import MaintenanceService
from .memory import MemoryService
from .model_client import ModelClient
from .moments import MomentsService
from .paths import ProfilePaths
from .settings import ModelConfigService, SettingsStore
from .singing import SingingService
from .storage.chat_db import ChatDB
from .storage.media import MediaStore
from .storage.memory_db import MemoryDB
from .tasks import DiaryService, DynamicInteractionRunner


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
