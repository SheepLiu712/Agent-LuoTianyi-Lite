from __future__ import annotations

import os
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class PathError(RuntimeError):
    pass


_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def default_install_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    env = os.environ.get("AGENTLUO_CHAT_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    # src/agentluo_lite/infrastructure/platform/paths.py → 仓库根目录（开发运行）
    return Path(__file__).resolve().parents[4]


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


@dataclass(frozen=True)
class ProfilePaths:
    version: str
    directory: Path

    @property
    def chat_db(self) -> Path:
        return self.directory / "chat.sqlite"

    @property
    def memory_db(self) -> Path:
        return self.directory / "memory.sqlite"

    @property
    def media_dir(self) -> Path:
        return self.directory / "media"

    @property
    def settings_file(self) -> Path:
        return self.directory / "settings.json"

    def ensure(self) -> "ProfilePaths":
        self.directory.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        # 档案布局自带正本数据库文件；首次打开时由存储层建表
        for database in (self.chat_db, self.memory_db):
            if not database.exists():
                database.touch()
        return self


class InstallPaths:
    """安装根目录与本地档案布局（与当前工作目录无关）。"""

    def __init__(self, root: Path | None = None, *, resources: Path | None = None) -> None:
        self.root = Path(root).resolve() if root else default_install_root()
        resources = resources or self.root / "resources"
        # PyInstaller onedir 默认把只读数据放在 _internal；冻结运行时允许从 _MEIPASS 读取随包资源
        if not resources.is_dir() and getattr(sys, "frozen", False):
            bundled = Path(getattr(sys, "_MEIPASS", self.root)) / "resources"
            if bundled.is_dir():
                resources = bundled
        self.resources = resources
        self.data = self.root / "data"
        self.current_file = self.data / "current"
        self.profiles = self.data / "profiles"
        self.secrets_dir = self.data / "secrets"
        self.indexes = self.data / "indexes"
        self.cache = self.data / "cache"
        self.logs = self.data / "logs"
        self._active: ProfilePaths | None = None

    def ensure(self) -> "InstallPaths":
        try:
            for directory in (self.data, self.profiles, self.secrets_dir, self.indexes, self.cache, self.logs):
                directory.mkdir(parents=True, exist_ok=True)
            probe = self.data / (".write-test-" + secrets.token_hex(4))
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            raise PathError(f"安装目录不可写：{self.root}（请移动到可写目录后重试）") from exc
        return self

    def validate_version(self, version: str) -> str:
        if not isinstance(version, str) or not _VERSION_RE.match(version):
            raise PathError("档案版本标识非法")
        return version

    def new_version(self) -> str:
        return "p" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(2)

    def profile(self, version: str | None = None) -> ProfilePaths:
        if version is None:
            active = self.active_version()
            if active is None:
                raise PathError("尚未建立本地档案")
            version = active
        version = self.validate_version(version)
        return ProfilePaths(version=version, directory=self.profiles / version).ensure()

    def active_version(self) -> str | None:
        if not self.current_file.is_file():
            return None
        try:
            value = self.current_file.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not value or not _VERSION_RE.match(value):
            return None
        if not (self.profiles / value).is_dir():
            return None
        return value

    def active_profile(self) -> ProfilePaths:
        version = self.active_version()
        if version is None:
            raise PathError("尚未建立本地档案")
        profile = ProfilePaths(version=version, directory=self.profiles / version)
        return profile

    def switch_current(self, version: str) -> None:
        self.validate_version(version)
        if not (self.profiles / version).is_dir():
            raise PathError(f"档案目录不存在：{version}")
        _write_atomic(self.current_file, version + "\n")
        self._active = ProfilePaths(version=version, directory=self.profiles / version)

    def create_profile(self, version: str | None = None, *, activate: bool = True) -> ProfilePaths:
        version = self.validate_version(version or self.new_version())
        profile = self.profile(version)
        if activate:
            self.switch_current(version)
        return profile

    def cache_dir(self, version: str, kind: str) -> Path:
        path = self.cache / self.validate_version(version) / kind
        path.mkdir(parents=True, exist_ok=True)
        return path

    def index_dir(self, version: str) -> Path:
        path = self.indexes / self.validate_version(version)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def ensure_active_profile(self) -> ProfilePaths:
        self.ensure()
        version = self.active_version()
        if version is None:
            return self.create_profile()
        return self.profile(version)


def write_json_atomic(path: Path, payload: object) -> None:
    import json

    _write_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))
