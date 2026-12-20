from __future__ import annotations

import sys
from pathlib import Path

import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from luotianyi.app_paths import AppPaths  # noqa: E402
from luotianyi.config import Config, ConfigStore, build_default_config  # noqa: E402
from luotianyi.core.db import Database  # noqa: E402


@pytest.fixture()
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths.detect(tmp_path / "home", root=ROOT)


@pytest.fixture()
def config(paths: AppPaths) -> Config:
    store = ConfigStore(paths.config_file)
    return store.save(build_default_config())


@pytest.fixture()
def db(paths: AppPaths) -> Database:
    database = Database(paths.db_path)
    from luotianyi.maintenance import ensure_singletons

    ensure_singletons(database)
    try:
        yield database
    finally:
        database.close()
