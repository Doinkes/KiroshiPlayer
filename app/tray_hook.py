"""Низкоуровневый хук колеса мыши для иконки в трее (Windows)."""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
from ctypes import wintypes

logger = logging.getLogger("kiroshi.tray")

WM_MOUSEWHEEL = 0x020A
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

LRESULT = ctypes.c_ssize_t
HHOOK = ctypes.c_void_p
HOOKPROC = ctypes.WINFUNCTYPE(
    LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
)


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


if sys.platform == "win32":
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _USER32.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        HOOKPROC,
        wintypes.HMODULE,
        wintypes.DWORD,
    ]
    _USER32.SetWindowsHookExW.restype = HHOOK
    _USER32.UnhookWindowsHookEx.argtypes = [HHOOK]
    _USER32.UnhookWindowsHookEx.restype = wintypes.BOOL
    _USER32.CallNextHookEx.argtypes = [
        HHOOK,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _USER32.CallNextHookEx.restype = LRESULT
    _USER32.GetMessageW.argtypes = [
        ctypes.POINTER(MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _USER32.GetMessageW.restype = ctypes.c_int
    _USER32.PeekMessageW.argtypes = [
        ctypes.POINTER(MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _USER32.PeekMessageW.restype = wintypes.BOOL
    _USER32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    _USER32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    _USER32.DispatchMessageW.restype = LRESULT
    _USER32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _USER32.PostThreadMessageW.restype = wintypes.BOOL
    _KERNEL32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _KERNEL32.GetModuleHandleW.restype = wintypes.HMODULE
    _KERNEL32.GetCurrentThreadId.restype = wintypes.DWORD
else:
    _USER32 = None
    _KERNEL32 = None


def monitor_physical_rects() -> dict[str, tuple[int, int, int, int]]:
    """Физические прямоугольники мониторов по имени устройства."""
    if _USER32 is None:
        return {}
    user32 = _USER32
    result: dict[str, tuple[int, int, int, int]] = {}

    @ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )
    def callback(hmonitor, _hdc, _rect, _data):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            rect = info.rcMonitor
            result[str(info.szDevice).casefold()] = (
                int(rect.left),
                int(rect.top),
                int(rect.right - rect.left),
                int(rect.bottom - rect.top),
            )
        return True

    proc = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HANDLE,
        wintypes.HDC,
        ctypes.POINTER(RECT),
        wintypes.LPARAM,
    )
    user32.GetMonitorInfoW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(MONITORINFOEXW),
    ]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(RECT),
        proc,
        wintypes.LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return result


class TrayWheelHook:
    """Ловит колесо над иконкой в трее и складывает дельты в очередь."""

    def __init__(self, rect_getter) -> None:  # noqa: ANN001
        self._rect_getter = rect_getter
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._hook = None
        self._stop_requested = False
        self._lock = threading.RLock()
        self._proc = HOOKPROC(self._callback)
        self.events: queue.SimpleQueue[int] = queue.SimpleQueue()

    @property
    def available(self) -> bool:
        return sys.platform == "win32"

    def start(self) -> None:
        if not self.available:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested = False
            thread = threading.Thread(
                target=self._run, name="KiroshiTrayWheel", daemon=True
            )
            self._thread = thread
        thread.start()

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            self._thread = None
            self._stop_requested = True
            thread_id = self._thread_id
        if thread is None:
            return
        if thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(
                    thread_id, WM_QUIT, 0, 0
                )
            except Exception:  # noqa: BLE001
                pass
        try:
            thread.join(timeout=1.0)
        except RuntimeError:
            pass
        if thread.is_alive():
            logger.warning("поток хука колеса не завершился за 1 с")

    def _run(self) -> None:
        current = threading.current_thread()
        try:
            user32 = _USER32
            kernel32 = _KERNEL32
            if user32 is None or kernel32 is None:
                return
            self._thread_id = int(kernel32.GetCurrentThreadId())
            with self._lock:
                if self._stop_requested:
                    return
            message = MSG()
            # Создаём очередь сообщений до установки низкоуровневого хука.
            user32.PeekMessageW(
                ctypes.byref(message), None, 0, 0, PM_NOREMOVE
            )
            module = kernel32.GetModuleHandleW(None)
            self._hook = user32.SetWindowsHookExW(
                WH_MOUSE_LL, self._proc, module, 0
            )
            if not self._hook:
                logger.warning(
                    "Не удалось установить хук колеса мыши: %s",
                    ctypes.get_last_error(),
                )
                return
            with self._lock:
                if self._stop_requested:
                    return
            while user32.GetMessageW(
                ctypes.byref(message), None, 0, 0
            ) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            if self._hook:
                try:
                    _USER32.UnhookWindowsHookEx(self._hook)
                except Exception:  # noqa: BLE001
                    pass
                self._hook = None
            self._thread_id = 0
            with self._lock:
                if self._thread is current and not self._stop_requested:
                    # Хук не установился или поток завершился сам —
                    # разрешаем повторный запуск.
                    self._thread = None

    def _callback(self, n_code, w_param, l_param):  # noqa: ANN001
        if n_code == HC_ACTION and w_param == WM_MOUSEWHEEL:
            try:
                info = ctypes.cast(
                    l_param, ctypes.POINTER(MSLLHOOKSTRUCT)
                ).contents
                rect = self._rect_getter()
                if rect is not None:
                    x, y, width, height = rect
                    px = int(info.pt.x)
                    py = int(info.pt.y)
                    if (
                        x <= px < x + width
                        and y <= py < y + height
                    ):
                        delta = ctypes.c_short(
                            (int(info.mouseData) >> 16) & 0xFFFF
                        ).value
                        if delta:
                            self.events.put(delta)
                        return 1
            except Exception:  # noqa: BLE001
                pass
        return _USER32.CallNextHookEx(None, n_code, w_param, l_param)
