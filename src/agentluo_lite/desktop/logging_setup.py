"""本地日志：写入安装目录 data/logs，自动脱敏常见密钥/令牌格式。"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from agentluo_lite.infrastructure.redaction import redact


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        clean = message
        clean = redact(clean)
        if clean != message:
            record.msg = clean
            record.args = ()
        return True


class RedactingFormatter(logging.Formatter):
    """最终输出层统一脱敏：包含异常 traceback 与堆栈文本。"""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(logs_dir: Path) -> Path:
    logs_dir = Path(logs_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "app.log"
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    formatter = RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    redact = RedactFilter()
    try:
        file_handler = RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redact)
        root.addHandler(file_handler)
    except OSError:
        pass
    if sys.stderr is not None:
        try:
            console = logging.StreamHandler(sys.stderr)
            console.setFormatter(formatter)
            console.addFilter(redact)
            root.addHandler(console)
        except Exception:  # noqa: BLE001
            pass
    for noisy in ("httpx", "httpcore", "chromadb", "urllib3", "PIL", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return log_file
