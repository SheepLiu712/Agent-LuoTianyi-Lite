"""按安装根目录隔离的单实例互斥与窗口路由（Windows Win32，不依赖 Qt）。"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterator, Protocol

log = logging.getLogger(__name__)

ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9


class AcquireStatus(str, Enum):
    ACQUIRED = "acquired"
    DUPLICATE = "duplicate"
    BYPASSED = "bypassed"
    ERROR = "error"


class SingleInstanceError(RuntimeError):
    pass


@dataclass(frozen=True)
class InstallIdentity:
    canonical_path: str
    digest: str
    mutex_name: str
    window_property: str


def canonical_install_root(root: str | os.PathLike[str]) -> str:
    """展开并解析安装根（含符号链接/ junction），再归一化大小写与分隔符。"""
    path = Path(root).expanduser()
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        resolved = path.absolute()
    text = os.path.normcase(os.path.normpath(str(resolved)))
    if os.name == "nt":
        if text.startswith("\\\\?\\unc\\"):
            text = "\\\\" + text[8:]
        elif text.startswith("\\\\?\\"):
            text = text[4:]
    return text


def install_identity(root: str | os.PathLike[str]) -> InstallIdentity:
    canonical = canonical_install_root(root)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return InstallIdentity(
        canonical_path=canonical,
        digest=digest,
        mutex_name=f"Local\\AgentluoChat-Lite-{digest}",
        window_property=f"AgentluoChatLite.InstallRoot.{digest}",
    )


class KernelApi(Protocol):
    def create_mutex(self, name: str) -> tuple[int | None, int]: ...

    def close_handle(self, handle: int) -> bool: ...


class WindowApi(Protocol):
    def set_property(self, hwnd: int, name: str, value: int) -> bool: ...

    def get_property(self, hwnd: int, name: str) -> int | None: ...

    def remove_property(self, hwnd: int, name: str) -> int | None: ...

    def find_window_with_property(self, name: str) -> int | None: ...

    def activate_window(self, hwnd: int) -> bool: ...


class Win32Kernel:
    """kernel32 句柄 API；全部显式声明指针宽度原型，启用 last-error 隔离。"""

    def __init__(self) -> None:
        from ctypes import wintypes

        self._dll = ctypes.WinDLL("kernel32", use_last_error=True)
        self._create_mutex = self._dll.CreateMutexW
        self._create_mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self._create_mutex.restype = wintypes.HANDLE
        self._close_handle = self._dll.CloseHandle
        self._close_handle.argtypes = [wintypes.HANDLE]
        self._close_handle.restype = wintypes.BOOL

    def create_mutex(self, name: str) -> tuple[int | None, int]:
        ctypes.set_last_error(0)
        handle = self._create_mutex(None, False, name)
        last_error = int(ctypes.get_last_error())
        if not handle:
            return None, last_error
        return int(handle), last_error

    def close_handle(self, handle: int) -> bool:
        return bool(self._close_handle(handle))


class Win32Windows:
    """user32 窗口属性/路由 API；路由只认按安装根生成的属性名，不读取标题。"""

    def __init__(self) -> None:
        from ctypes import wintypes

        self._dll = ctypes.WinDLL("user32", use_last_error=True)
        self._EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self._enum_windows = self._dll.EnumWindows
        self._enum_windows.argtypes = [self._EnumWindowsProc, wintypes.LPARAM]
        self._enum_windows.restype = wintypes.BOOL
        self._get_prop = self._dll.GetPropW
        self._get_prop.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        self._get_prop.restype = wintypes.HANDLE
        self._set_prop = self._dll.SetPropW
        self._set_prop.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
        self._set_prop.restype = wintypes.BOOL
        self._remove_prop = self._dll.RemovePropW
        self._remove_prop.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        self._remove_prop.restype = wintypes.HANDLE
        self._is_window = self._dll.IsWindow
        self._is_window.argtypes = [wintypes.HWND]
        self._is_window.restype = wintypes.BOOL
        self._show_window = self._dll.ShowWindow
        self._show_window.argtypes = [wintypes.HWND, ctypes.c_int]
        self._show_window.restype = wintypes.BOOL
        self._set_foreground = self._dll.SetForegroundWindow
        self._set_foreground.argtypes = [wintypes.HWND]
        self._set_foreground.restype = wintypes.BOOL

    def set_property(self, hwnd: int, name: str, value: int) -> bool:
        return bool(self._set_prop(hwnd, name, value))

    def get_property(self, hwnd: int, name: str) -> int | None:
        value = self._get_prop(hwnd, name)
        return int(value) if value else None

    def remove_property(self, hwnd: int, name: str) -> int | None:
        value = self._remove_prop(hwnd, name)
        return int(value) if value else None

    def find_window_with_property(self, name: str) -> int | None:
        found: list[int] = []

        def callback(hwnd: int, _lparam: int) -> bool:  # noqa: ANN001
            if hwnd and self._get_prop(hwnd, name) and self._is_window(hwnd):
                found.append(int(hwnd))
                return False
            return True

        callback_proc = self._EnumWindowsProc(callback)
        self._enum_windows(callback_proc, 0)
        return found[0] if found else None

    def activate_window(self, hwnd: int) -> bool:
        if not hwnd or not self._is_window(hwnd):
            return False
        # ShowWindow 返回“先前是否可见”；托盘隐藏窗口返回 0 属正常，不能据此判失败。
        self._show_window(hwnd, SW_RESTORE)
        return bool(self._set_foreground(hwnd))


class SingleInstanceGuard:
    """持有某安装根的单实例互斥量，并可登记/移除该根专属的窗口属性。"""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        kernel: KernelApi | None = None,
        windows_api: WindowApi | None = None,
        platform: str | None = None,
    ) -> None:
        self.identity = install_identity(root)
        self._kernel = kernel
        self._windows_api = windows_api
        self._platform = os.name if platform is None else platform
        self._handle: int | None = None
        self._attached_hwnd: int | None = None
        self._closed = False
        self.status = AcquireStatus.ERROR
        self.error = ""
        self.activation_attempted = False
        self.activation_succeeded = False

    @property
    def handle(self) -> int | None:
        return self._handle

    def acquire(self, *, allow_multiple: bool = False) -> AcquireStatus:
        if self._closed:
            raise SingleInstanceError("单实例保护已关闭")
        if self._platform != "nt" or allow_multiple:
            self.status = AcquireStatus.BYPASSED
            return self.status
        try:
            if self._kernel is None:
                self._kernel = Win32Kernel()
        except Exception as exc:  # noqa: BLE001
            self.status = AcquireStatus.ERROR
            self.error = f"无法加载 Windows 单实例接口：{exc}"
            return self.status
        try:
            handle, last_error = self._kernel.create_mutex(self.identity.mutex_name)
        except Exception as exc:  # noqa: BLE001
            self.status = AcquireStatus.ERROR
            self.error = f"创建实例互斥量失败：{exc}"
            return self.status
        if not handle:
            self.status = AcquireStatus.ERROR
            self.error = f"创建实例互斥量失败（Win32 错误 {last_error}）"
            return self.status
        if last_error == ERROR_ALREADY_EXISTS:
            try:
                self._kernel.close_handle(handle)
            except Exception:  # noqa: BLE001
                log.exception("关闭重复的互斥量句柄失败")
            self.status = AcquireStatus.DUPLICATE
            self._activate_existing()
            return self.status
        self._handle = int(handle)
        self.status = AcquireStatus.ACQUIRED
        return self.status

    def _activate_existing(self) -> None:
        self.activation_attempted = True
        try:
            windows = self._windows()
            hwnd = windows.find_window_with_property(self.identity.window_property)
            if hwnd is None:
                self.error = "同一安装目录已有实例运行，但未找到其主窗口。请从系统托盘恢复已有实例。"
                return
            self.activation_succeeded = bool(windows.activate_window(int(hwnd)))
            if not self.activation_succeeded:
                self.error = "同一安装目录已有实例运行，但未能将窗口切到前台。请从系统托盘恢复已有实例。"
        except Exception as exc:  # noqa: BLE001
            self.activation_succeeded = False
            self.error = f"同一安装目录已有实例运行，但唤起窗口失败：{exc}"

    def _windows(self) -> WindowApi:
        if self._windows_api is None:
            self._windows_api = Win32Windows()
        return self._windows_api

    def attach_window(self, hwnd: int) -> None:
        if self._closed:
            raise SingleInstanceError("单实例保护已关闭")
        if self.status is AcquireStatus.BYPASSED:
            return
        if self.status is not AcquireStatus.ACQUIRED or self._handle is None:
            raise SingleInstanceError("当前进程未持有该安装目录的单实例锁")
        value = int(hwnd)
        if value <= 0:
            raise SingleInstanceError("窗口句柄无效，无法登记单实例窗口标识")
        if self._attached_hwnd is not None:
            if self._attached_hwnd == value:
                return
            raise SingleInstanceError("单实例窗口标识已绑定到另一个窗口")
        try:
            ok = bool(self._windows().set_property(value, self.identity.window_property, self._handle))
        except Exception as exc:  # noqa: BLE001
            raise SingleInstanceError(f"无法登记单实例窗口标识：{exc}") from exc
        if not ok:
            raise SingleInstanceError("无法登记单实例窗口标识（SetPropW 失败）")
        self._attached_hwnd = value

    def detach_window(self) -> None:
        hwnd, self._attached_hwnd = self._attached_hwnd, None
        if hwnd is None or self._windows_api is None:
            return
        try:
            self._windows_api.remove_property(hwnd, self.identity.window_property)
        except Exception:  # noqa: BLE001
            log.exception("移除单实例窗口标识失败")

    @contextmanager
    def registered_window(self, hwnd: int) -> Iterator[None]:
        self.attach_window(hwnd)
        try:
            yield
        finally:
            self.detach_window()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.detach_window()
        handle, self._handle = self._handle, None
        if handle is None or self._kernel is None:
            return
        try:
            self._kernel.close_handle(handle)
        except Exception:  # noqa: BLE001
            log.exception("关闭实例互斥量句柄失败")
