"""AgentluoChat-Lite 入口：独立 Windows 桌面程序（PySide6 Widgets + 原生 Live2D）。"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import sys
from pathlib import Path

from .paths import InstallPaths, default_install_root

log = logging.getLogger(__name__)
_MUTEX_HANDLE = None
WINDOW_TITLE = "洛天依 · AgentluoChat Lite"


def _activate_existing_window() -> bool:
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        found: list[int] = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, lparam):  # noqa: ANN001
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, length + 1)
                if "洛天依 · AgentluoChat Lite" in buffer.value:
                    found.append(int(hwnd))
            return True

        user32.EnumWindows(EnumWindowsProc(callback), 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:  # noqa: BLE001
        return False


def _acquire_single_instance(allow_multiple: bool) -> bool:
    global _MUTEX_HANDLE
    if os.name != "nt" or allow_multiple:
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Local\\AgentluoChat-Lite-SingleInstance")
        if not handle:
            return True
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            _activate_existing_window()
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:  # noqa: BLE001
        return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="agentluo-lite", description="AgentluoChat Lite 本地桌面程序")
    parser.add_argument("--root", type=Path, default=None, help="安装根目录（默认可执行文件所在目录）")
    parser.add_argument("--smoke", action="store_true", help="内存/界面冒烟模式：启动后截图并退出")
    parser.add_argument("--smoke-out", type=Path, default=None, help="冒烟报告 JSON（截图保存在同名 .png）")
    parser.add_argument("--smoke-delay", type=float, default=2500.0, help="冒烟截图前等待毫秒")
    parser.add_argument("--allow-multiple", action="store_true", help="跳过单实例互斥（测试用）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = (args.root or default_install_root()).expanduser().resolve()
    try:
        paths = InstallPaths(root).ensure()
    except Exception as exc:  # noqa: BLE001
        print(f"无法创建或写入安装目录：{exc}", file=sys.stderr)
        return 1
    from .desktop.logging_setup import setup_logging

    setup_logging(paths.logs)
    # 原生 Live2D 初始化必须在创建 QApplication 之前
    from .desktop.live2d import prepare_live2d

    native_ready = prepare_live2d()
    if not _acquire_single_instance(bool(args.allow_multiple or args.smoke)):
        return 0
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QApplication

    from .desktop.engine import EngineThread
    from .desktop.main_window import MainWindow

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("AgentluoChat Lite")
    app.setOrganizationName("Agentluo")
    app.setQuitOnLastWindowClosed(False)
    resources = root / "resources"
    if not resources.is_dir():
        bundled = Path(getattr(sys, "_MEIPASS", root)) / "resources"
        if bundled.is_dir():
            resources = bundled
    smoke_report: Path | None = args.smoke_out
    engine = EngineThread(root)
    window = MainWindow(engine, root, resources, ui_state_path=paths.data / "ui_state.ini", smoke_mode=bool(args.smoke))
    window.show()
    engine.start()

    if args.smoke:
        report_path = smoke_report
        if report_path is None:
            report_path = paths.data / "logs" / "smoke-report.json"
        if report_path.suffix.lower() == ".png":
            shot_path = report_path
            report_path = report_path.with_suffix(".json")
        else:
            shot_path = report_path.with_suffix(".png")
        finished = {"done": False}

        def capture() -> None:
            if finished["done"]:
                return
            finished["done"] = True
            shot_ok = False
            try:
                shot_ok = bool(window.grab().save(str(shot_path)))
            except Exception:  # noqa: BLE001
                shot_ok = False
            payload = {
                "ok": bool(window._ready and shot_ok),
                "ready": bool(window._ready),
                "screenshot": str(shot_path),
                "screenshot_ok": shot_ok,
                "native_live2d": bool(native_ready),
                "live2d_ready": bool(window.stage.live.ready),
                "live2d_error": window.stage.live.error,
                "expression_ids": window.stage.live.expression_ids(),
                "window_size": [window.width(), window.height()],
                "events_seen": window.events_count,
                "tray_available": window.tray is not None,
                "models_ready": {k: bool(v.get("ready")) for k, v in ((window.models.get("purposes") or {}).items())},
                "packaged_songs": bool((window.boot.get("singing") or {}).get("packaged", False)),
                "root": str(root),
                "smoke": True,
            }
            try:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            window.request_quit()

        def on_failed(message: str) -> None:
            if finished["done"]:
                return
            finished["done"] = True
            try:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(json.dumps({"ok": False, "error": message, "smoke": True}, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            window.request_quit()

        engine.ready.connect(lambda _boot: QTimer.singleShot(int(max(300.0, args.smoke_delay)), capture))
        engine.failed.connect(on_failed)
        QTimer.singleShot(int(max(8000.0, args.smoke_delay + 9000.0)), lambda: (on_failed("冒烟超时"), app.quit()))

    code = app.exec()
    if engine.isRunning():
        engine.request_shutdown()
        if not engine.wait(6000):
            engine.terminate()
            engine.wait(1500)
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
