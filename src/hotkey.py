"""全局热键。

优先使用 Win32 ``RegisterHotKey``（系统级注册）：
  * 能明确检测热键是否被其他程序占用（注册返回失败）；
  * 不依赖键盘钩子，在游戏全屏 / 高权限窗口抢焦点时更稳定；
若系统级注册失败（被占用或环境不支持），自动回退到 pynput 键盘钩子。
"""
from __future__ import annotations

import ctypes
import time
from typing import Optional, Tuple

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

# --------------------------------------------------------------- 组合键解析
_MOD_FLAG = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004, "win": 0x0008}
_MOD_ALIAS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
    "cmd": "win",
    "super": "win",
    "meta": "win",
}
_VK = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
}
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _VK[_c.lower()] = ord(_c)
for _d in "0123456789":
    _VK[_d] = ord(_d)
    # 小键盘数字是**另一组虚拟键码**（0x60 起）：设了 Ctrl+0 却按小键盘没反应，
    # 是最容易让人以为「热键没生效」的坑，所以两个都认（见 rush_page.hotkey_bindings）
    _VK["numpad" + _d] = 0x60 + int(_d)
for _i in range(1, 25):
    _VK["f%d" % _i] = 0x70 + _i - 1

_NICE = {
    "ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift",
    "win": "Win", "cmd": "Win", "super": "Win", "meta": "Win",
}


def describe(combo: str) -> str:
    """'ctrl+w' -> 'Ctrl+W'、'ctrl+0' -> 'Ctrl+0'、'f9' -> 'F9'，用于界面显示。"""
    parts = [p.strip() for p in (combo or "").split("+") if p.strip()]
    out = []
    for p in parts:
        low = p.lower()
        if low in _NICE:
            out.append(_NICE[low])
        elif len(p) == 1:
            out.append(p.upper())
        elif low.startswith("f") and low[1:].isdigit():
            out.append(low.upper())          # f9 / f10 / f11 -> F9 / F10 / F11
        else:
            out.append(p)                    # 其余原样（可能本身就是大写）
    return "+".join(out)


def win_combo(combo: str) -> Optional[Tuple[int, int]]:
    """把 'ctrl+w' 解析为 Win32 的 (modifiers, virtual-key) 组合。

    没有修饰键的组合（如裸 `f10`）**故意**不解析成 win32 热键，让它回退到
    pynput 监听。原因（2026-10-24 用户实测）：`RegisterHotKey` 是**拦截式**
    注册，会把该键从系统输入里吃掉——游戏里的 F10 就再也收不到了；
    而 pynput 只监听不拦截，用户按 F10 既能触发停止，游戏也照常收到。
    裸 F10 在本工具提权（与游戏同为管理员）后能正常监听到。
    """
    parts = [p.strip().lower() for p in (combo or "").split("+") if p.strip()]
    mods, vk = 0, None
    for p in parts:
        if p in _MOD_ALIAS:
            mods |= _MOD_FLAG[_MOD_ALIAS[p]]
        elif p in _VK:
            vk = _VK[p]
    if vk is None or mods == 0:
        return None
    return mods, vk


def bare_vk(combo: str) -> Optional[int]:
    """不带修饰键的单键（如 'f9'）返回虚拟键码，其余返回 None。

    给低级键盘钩子（keyhook.py）用：这类键**不能**用 RegisterHotKey 注册，
    否则会被系统吃掉、游戏再也收不到 F9/F10（见 win_combo 的说明）。
    """
    parts = [p.strip().lower() for p in (combo or "").split("+") if p.strip()]
    if len(parts) != 1:
        return None
    return _VK.get(parts[0])


def to_pynput_combo(combo: str) -> str:
    parts = [p.strip().lower() for p in (combo or "").split("+") if p.strip()]
    table = {
        "ctrl": "<ctrl>", "control": "<ctrl>", "alt": "<alt>", "shift": "<shift>",
        "win": "<cmd>", "cmd": "<cmd>", "super": "<cmd>", "meta": "<cmd>",
    }
    return "+".join(table.get(p, p) for p in parts)


# --------------------------------------------------------------- Win32 支持
WM_HOTKEY = 0x0312
_HK_ID = 0xA171  # 任意固定 ID


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hWnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint),
        ("pt_x", ctypes.c_long),
        ("pt_y", ctypes.c_long),
    ]


class _NativeFilter(QObject, QAbstractNativeEventFilter):
    """截获发往本进程窗口的 WM_HOTKEY 消息。"""

    def __init__(self, service: "HotkeyService"):
        QObject.__init__(self)
        QAbstractNativeEventFilter.__init__(self)
        self._svc = service

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        try:
            et = bytes(eventType) if eventType is not None else b""
            if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                addr = int(message)
                if addr:
                    msg = ctypes.cast(addr, ctypes.POINTER(_MSG)).contents
                    # 必须校验热键 ID：进程里可能有别的 WM_HOTKEY
                    # （如「按键模拟」的热键），不能见 WM_HOTKEY 就抢
                    if msg.message == WM_HOTKEY and msg.wParam == _HK_ID:
                        self._svc._fire()
                        return True
        except Exception:
            pass
        return False


class HotkeyService(QObject):
    """统一热键接口：Win32 优先，失败回退 pynput。"""

    activated = Signal()

    def __init__(self, qapp, host_widget):
        super().__init__()
        self._app = qapp
        self._host = host_widget
        self._filter: Optional[_NativeFilter] = None
        self._registered = False
        self._pynput = None
        self.combo = ""
        self.method = ""  # "win32" / "pynput" / ""
        self._last_fire = 0.0

    # ------------------------------------------------------------ 对外接口
    def start(self, combo: str) -> Tuple[bool, str]:
        """注册热键，返回 (是否成功, 使用的方式)。"""
        self.stop()
        self.combo = combo
        if self._try_win32(combo):
            self.method = "win32"
            return True, "win32"
        if self._try_pynput(combo):
            self.method = "pynput"
            return True, "pynput"
        self.method = ""
        return False, ""

    def rebind(self, combo: str) -> Tuple[bool, str]:
        return self.start(combo)

    def stop(self) -> None:
        if self._registered:
            try:
                ctypes.windll.user32.UnregisterHotKey(ctypes.c_void_p(self._hwnd()), _HK_ID)
            except Exception:
                pass
            self._registered = False
        if self._filter is not None:
            try:
                self._app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._filter = None
        if self._pynput is not None:
            try:
                self._pynput.stop()
            except Exception:
                pass
            self._pynput = None

    # ------------------------------------------------------------ 内部实现
    def _hwnd(self) -> int:
        try:
            return int(self._host.winId())
        except Exception:
            return 0

    def _try_win32(self, combo: str) -> bool:
        parsed = win_combo(combo)
        if not parsed:
            return False
        mods, vk = parsed
        hwnd = self._hwnd()
        if not hwnd:
            return False
        try:
            ok = bool(
                ctypes.windll.user32.RegisterHotKey(ctypes.c_void_p(hwnd), _HK_ID, mods, vk)
            )
        except Exception:
            ok = False
        if not ok:
            return False
        self._filter = _NativeFilter(self)
        self._app.installNativeEventFilter(self._filter)
        self._registered = True
        return True

    def _try_pynput(self, combo: str) -> bool:
        try:
            from pynput import keyboard

            hk = keyboard.GlobalHotKeys({to_pynput_combo(combo): self._fire})
            hk.daemon = True
            hk.start()
            self._pynput = hk
            return True
        except Exception:
            self._pynput = None
            return False

    def _fire(self) -> None:
        # Qt 会同时以 generic / dispatcher 两种类型上报同一条 WM_HOTKEY，需去抖
        now = time.monotonic()
        if now - self._last_fire < 0.25:
            return
        self._last_fire = now
        self.activated.emit()
