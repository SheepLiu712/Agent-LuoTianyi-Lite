"""真实桌面冒烟：启动 Qt 桌面 + Live2D，检查桥就绪/表情调用，并验证进程树没有本地监听端口。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _process_tree(pid: int) -> list:
    import psutil

    try:
        parent = psutil.Process(pid)
    except psutil.Error:
        return []
    return [parent, *parent.children(recursive=True)]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--screenshot", default="")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--keep-data", action="store_true")
    args = parser.parse_args()
    data_dir = Path(tempfile.mkdtemp(prefix="agentluo-lite-smoke-"))
    screenshot = args.screenshot or str(data_dir / "smoke.png")
    command = [sys.executable, "-m", "luotianyi", "--smoke", "--data-dir", str(data_dir), "--screenshot", screenshot, "--smoke-timeout", str(int(args.timeout - 5))]
    process = subprocess.Popen(command, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    listeners: list[dict] = []
    process_names: set[str] = set()
    deadline = time.time() + args.timeout
    output_lines: list[str] = []
    try:
        import psutil

        while time.time() < deadline:
            for proc in _process_tree(process.pid):
                try:
                    process_names.add(proc.name())
                    for conn in proc.net_connections(kind="inet"):
                        if conn.status == psutil.CONN_LISTEN:
                            listeners.append({"pid": proc.pid, "name": proc.name(), "laddr": str(conn.laddr)})
                except (psutil.Error, OSError):
                    continue
            if process.poll() is not None:
                break
            time.sleep(0.15)
        remaining = max(0.0, min(10.0, deadline - time.time()))
        try:
            out, _ = process.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            process.kill()
            out, _ = process.communicate()
        output_lines = out.splitlines()
    finally:
        if process.poll() is None:
            process.kill()
    smoke_line = next((line for line in output_lines if line.startswith("SMOKE_RESULT ")), "")
    parsed: dict = {}
    if smoke_line:
        try:
            parsed = json.loads(smoke_line[len("SMOKE_RESULT "):])
        except ValueError:
            parsed = {}
    ok = bool(parsed.get("ok")) and parsed.get("expression_result") == "ok" and not listeners and process.returncode == 0
    report = {
        "ok": ok,
        "smoke": parsed,
        "listening_sockets": listeners[:10],
        "process_names": sorted(process_names),
        "returncode": process.returncode,
        "data_dir": str(data_dir),
        "screenshot": screenshot if Path(screenshot).is_file() else "",
        "tail": output_lines[-8:],
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        Path(args.json_out).write_text(text, encoding="utf-8")
    if not args.keep_data and data_dir.exists() and not args.screenshot:
        import shutil

        shutil.rmtree(data_dir, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

