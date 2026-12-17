"""裸键全局热键：自带 WH_KEYBOARD_LL 低级键盘钩子。

为什么不再用 pynput（2026-10-30 用户实测：「需要我按很多遍 F9 才有反应」）
--------------------------------------------------------------------------
pynput 的 ``GlobalHotKeys`` 用 ``HotKey.press()`` 判激活，而它是这么写的::

    if key in self._keys and key not in self._state:
        self._state.add(key)
        if self._state == self._keys:
            self._on_activate()

也就是说：**按下集合里已经有这个键，就再也不触发**，只能靠 keyup 把它从
``_state`` 里移出去。而 pynput 是在**键盘钩子回调线程里同步执行我们的
回调**的——本项目的回调要做：最小化窗口、查前台进程权限、发托盘气泡、
建 QThread 起播……这一套下来几十到几百毫秒，期间到达的 keyup 很容易丢。
一旦丢了 f9 的 keyup，``_state`` 里就永久留着 f9，之后**怎么按都没反应**，
直到某次 keyup 又恰好被收到——表现就是「随机按很多遍才理你一次」。
钩子回调超时还可能被 Windows 直接摘掉钩子（LowLevelHooksTimeout）。

本模块的做法
------------
* 自己 ``SetWindowsHookExW(WH_KEYBOARD_LL)``，回调里**只做字典查表 + 发
  Qt 信号**，微秒级返回；真正动作由 ``fired`` 信号排队到 GUI 线程执行；
* ``CallNextHookEx`` 原样放行，**不吞键**——游戏照常收到 F9（同 pynput
  与 win32 注册的区别，这是当初选 pynput 的原因）；
* 自己维护 按下/抬起 状态：只有「按下」才触发，按住不放产生的自动重复
  被过滤；某次抬起没收到也能靠 ``_STALE_RELEASE_S`` 超时自愈，不会永久卡死；
* **每 30 秒在钩子线程内重装一次**（2026-11-10 加）：Windows 会在回调超时
  （LowLevelHooksTimeout）时静默摘掉低级钩子，摘掉后应用侧毫无感知。
  见 ``rearm()`` 与 docs/需求-失控兜底.md §4。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Iterable, List, Set

from PySide6.QtCore import QObject, Signal

from logger import log

WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x10

# 钩子线程的自定义消息（WM_APP + 1）：请它在**自己的线程里**重装钩子。
# 为什么必须是钩子线程：`SetWindowsHookEx` 会把回调派给「安装它的那个线程」，
# 从别的线程重装等于把回调挪到一个没有消息泵的线程上，从此收不到任何按键。
WM_APP_REARM = 0x8000 + 1

# 挂钩子保活周期（秒）：2026-11-10 事故里，钩子被系统摘掉后 F11 静默失效
# 长达 9 小时，程序既不知道也没重装（docs/需求-失控兜底.md §4）。
# 定期重装是唯一能从应用侧确认「钩子还活着」的手段——`SetWindowsHookEx`
# 返回非空只代表当时装上去了，被系统摘掉时没有任何通知。
REARM_INTERVAL_S = 30.0

# 按下后多久没收到抬起就认为抬起丢了、重新接受这个键。
# 取 3 秒：正常人手最多按住 1~2 秒，超时后才允许重复触发，代价可忽略。
_STALE_RELEASE_S = 3.0

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


_LRESULT = ctypes.c_ssize_t
_HOOKPROC = ctypes.WINFUNCTYPE(_LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

# 32/64 位下不声明 argtypes 会把句柄截断成 32 位，钩子装上了却收不到消息
_user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD
]
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
_user32.UnhookWindowsHookEx.restype = wintypes.BOOL
_user32.CallNextHookEx.argtypes = [
    wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
]
_user32.CallNextHookEx.restype = _LRESULT
_user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
]
_user32.GetMessageW.restype = wintypes.BOOL
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
]
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class KeyHook(QObject):
    """监听指定虚拟键码的「按下」并发出 fired(vk)。

    fired 在钩子线程里 emit；连接方若是 GUI 线程里的 QObject 槽，Qt 会自动
    排队到 GUI 线程执行——**绝不**在钩子回调里干重活。
    """

    fired = Signal(int)

    def __init__(self, parent=None, ignore_injected: bool = True):
        super().__init__(parent)
        # 生产环境屏蔽别的程序注入的按键（避免自动化互相触发）；
        # 自动化测试要自己注入按键来验证钩子，所以留一个开关。
        self._ignore_injected = bool(ignore_injected)
        self._wanted: Set[int] = set()
        self._down: dict = {}
        self._thread: threading.Thread | None = None
        self._tid: int = 0
        self._hook = None
        self._proc = None
        self._ready = threading.Event()
        self._alive = False          # 保活线程的开关
        self._ka_thread: threading.Thread | None = None
        self.ok = False
        self.last_error = ""
        self.seen = 0            # 收到的按键次数（排查用）
        self.last_event_ts = 0.0  # 最后一次收到按键的时刻（排查「钩子是否还活着」）
        self.rearms = 0          # 成功重装次数（排查用）
        self._rearm_fails = 0

    # ------------------------------------------------------------ 生命周期
    def start(self, vks: Iterable[int]) -> bool:
        """安装钩子并开始监听这些 vk。失败返回 False（调用方回退 pynput）。"""
        self.stop()
        wanted: List[int] = sorted({int(v) for v in vks})
        if not wanted:
            return False
        self._wanted = set(wanted)
        self._down.clear()
        self.ok = False
        self.last_error = ""
        self._ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="KeyHook", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(2.0):
            self.last_error = "timeout"
        if not self.ok:
            log("keyhook 安装失败: %s" % (self.last_error or "unknown"))
            self.stop()
            return False
        log("keyhook 已安装 vk=%s" % ["0x%02X" % v for v in wanted])
        self._start_keepalive()
        return True

    def stop(self) -> None:
        self._alive = False
        ka = self._ka_thread
        self._ka_thread = None
        if ka is not None and ka.is_alive() and ka is not threading.current_thread():
            ka.join(0.5)
        if self._tid:
            try:
                _user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass
            self._tid = 0
        t = self._thread
        if t is not None and t.is_alive():
            t.join(1.5)
        self._thread = None
        self._hook = None
        self._proc = None
        self.ok = False
        self._down.clear()

    def wanted(self) -> List[int]:
        return sorted(self._wanted)

    # ------------------------------------------------------------ 保活
    def rearm(self) -> bool:
        """请钩子线程重装一次钩子（线程安全，只投一条消息）。

        2026-11-10 事故（docs/需求-失控兜底.md §4）：低级键盘钩子的回调要拿到
        GIL 才能执行；主线程一次 2 秒的整窗 OCR 扫描就足以让回调超时，
        Windows 会**静默摘掉**这个钩子（LowLevelHooksTimeout）。摘掉之后
        `self._hook` 句柄还在、`ok` 仍是 True，应用侧完全感知不到，
        表现就是「按 F11 一点反应都没有」且再也恢复不了。

        所以每 `REARM_INTERVAL_S` 秒主动重装一次：被摘掉也会在 30 秒内长回来。
        重装本身不写日志（一天 2880 行噪音），只在失败时写。
        """
        if not self._tid:
            return False
        try:
            _user32.PostThreadMessageW(self._tid, WM_APP_REARM, 0, 0)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _start_keepalive(self) -> None:
        self._alive = True
        if self._ka_thread is not None and self._ka_thread.is_alive():
            return
        self._ka_thread = threading.Thread(
            target=self._keepalive_loop, name="KeyHookKeepalive", daemon=True
        )
        self._ka_thread.start()

    def _keepalive_loop(self) -> None:
        step = 0.5
        ticks = max(1, int(REARM_INTERVAL_S / step))
        while self._alive:
            for _ in range(ticks):
                if not self._alive:
                    return
                time.sleep(step)
            if not self._alive:
                return
            self.rearm()

    def _rearm_hook(self) -> None:
        """在钩子线程里重装钩子（**只能**由 `_run` 的消息循环调用）。"""
        try:
            if self._hook:
                _user32.UnhookWindowsHookEx(self._hook)
        except Exception:  # noqa: BLE001
            pass
        self._hook = None
        try:
            hmod = _kernel32.GetModuleHandleW(None)
            self._hook = _user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc, hmod, 0
            )
        except Exception as e:  # noqa: BLE001
            self._hook = None
            self.last_error = "rearm exception: %s" % e
        if not self._hook:
            self._rearm_fails += 1
            self.ok = False
            log("keyhook 重装失败 err=%s（累计 %d 次）"
                % (ctypes.get_last_error(), self._rearm_fails))
            return
        self.ok = True
        self.rearms += 1

    # ------------------------------------------------------------ 钩子线程
    def _run(self) -> None:
        """跑在独立线程：装钩子 + 消息循环（低级钩子必须有消息泵）。"""
        self._tid = int(_kernel32.GetCurrentThreadId())
        self._proc = _HOOKPROC(self._on_hook)      # 必须持引用，否则被 GC
        try:
            hmod = _kernel32.GetModuleHandleW(None)
            self._hook = _user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc, hmod, 0
            )
        except Exception as e:  # noqa: BLE001
            self._hook = None
            self.last_error = "exception: %s" % e
        if not self._hook:
            if not self.last_error:
                self.last_error = "err=%s" % ctypes.get_last_error()
            self._tid = 0
            self._ready.set()
            return
        self.ok = True
        self._ready.set()
        msg = wintypes.MSG()
        while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_APP_REARM:
                # 保活重装：必须在**本线程**做（见 WM_APP_REARM 的说明）
                self._rearm_hook()
                continue
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        if self._hook:
            try:
                _user32.UnhookWindowsHookEx(self._hook)
            except Exception:  # noqa: BLE001
                pass
        self._hook = None

    # ------------------------------------------------------------ 钩子回调
    def _on_hook(self, ncode, wparam, lparam):  # noqa: ANN001
        # 这里是 Windows 的输入线程，必须尽快返回：只做查表 + emit
        try:
            if ncode == HC_ACTION:
                kb = ctypes.cast(
                    lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)
                ).contents
                vk = int(kb.vkCode)
                if not (self._ignore_injected and (int(kb.flags) & LLKHF_INJECTED)):
                    self._on_event(vk, int(wparam))
        except Exception:  # noqa: BLE001
            pass
        return _user32.CallNextHookEx(None, ncode, wparam, lparam)

    def _on_event(self, vk: int, event: int) -> None:
        if event in (WM_KEYDOWN, WM_SYSKEYDOWN):
            now = time.monotonic()
            prev = self._down.get(vk)
            if prev is not None and now - prev < _STALE_RELEASE_S:
                return          # 按住不放的自动重复，忽略
            self._down[vk] = now
            if vk in self._wanted:
                self.seen += 1
                self.last_event_ts = now
                self.fired.emit(vk)     # 跨线程 → GUI 线程排队执行
        elif event in (WM_KEYUP, WM_SYSKEYUP):
            self._down.pop(vk, None)
