"""一键检查：编译检查 + 全量测试。"""

from __future__ import annotations

import compileall
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ok = compileall.compile_dir(str(ROOT / "luotianyi"), quiet=1)
    if not ok:
        print("compileall 失败")
        return 1
    result = subprocess.run([sys.executable, "-m", "pytest", "tests", "-q"], cwd=str(ROOT))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())

