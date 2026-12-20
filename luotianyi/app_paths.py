from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

APP_DIRNAME = "AgentLuo-Lite"


def _default_home() -> Path:
    env = os.environ.get("AGENTLUO_LITE_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_DIRNAME
    return Path.home() / ".local" / "share" / "agentluo-lite"


def _bundled_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))  # type: ignore[attr-defined]
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class AppPaths:
    home: Path
    root: Path

    @property
    def assets_dir(self) -> Path:
        return self.root / "assets"

    @property
    def ui_dir(self) -> Path:
        return self.assets_dir / "ui"

    @property
    def config_file(self) -> Path:
        return self.home / "config.json"

    @property
    def data_dir(self) -> Path:
        return self.home / "data"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "agentluo-lite.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def backups_dir(self) -> Path:
        return self.home / "backups"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    @property
    def singing_dir(self) -> Path:
        return self.data_dir / "singing" / "luotianyi"

    @property
    def knowledge_dir(self) -> Path:
        return self.data_dir / "knowledge"

    @property
    def citywalk_reports_dir(self) -> Path:
        return self.data_dir / "citywalk_reports"

    @property
    def song_learner_work_dir(self) -> Path:
        return self.data_dir / "song_learner_work"

    @property
    def webengine_dir(self) -> Path:
        return self.cache_dir / "webengine"

    def ensure(self) -> "AppPaths":
        for directory in (
            self.home,
            self.data_dir,
            self.media_dir,
            self.audio_dir,
            self.backups_dir,
            self.logs_dir,
            self.cache_dir,
            self.singing_dir,
            self.knowledge_dir,
            self.citywalk_reports_dir,
            self.song_learner_work_dir,
            self.webengine_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        return self

    @classmethod
    def detect(cls, home: str | os.PathLike[str] | None = None, *, root: str | os.PathLike[str] | None = None) -> "AppPaths":
        resolved_home = Path(home).expanduser().resolve() if home else _default_home()
        resolved_root = Path(root).expanduser().resolve() if root else _bundled_root()
        return cls(home=resolved_home, root=resolved_root).ensure()

