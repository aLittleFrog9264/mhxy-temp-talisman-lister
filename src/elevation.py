"""进程权限工具：管理员提权、以及 Windows UIPI 造成的「输入不可达」判定。

为什么需要这个模块（2026-10-24 实测取证）：

  《梦幻西游：时空》客户端进程 `MyTabCtrl_x64r` 以**管理员身份**运行
  （完整性级别 High = 0x3000），而本工具默认是 Medium（0x2000）。
  Windows 的 UIPI（用户界面特权隔离）规定：低完整性级别进程的
  **低级鼠标/键盘钩子收不到发往高完整性级别窗口的输入**，而且
  `SendInput` 的注入也会被静默丢弃——两者都不会报错。

  于是表现就是「录制只录到程序自己的按钮，游戏里的点击一个都进不来」。
  唯一可靠的解法是让本程序与目标程序同级：启动时以管理员身份运行。

本模块只做四件事：
  1. `is_elevated()`           是否已是管理员；
  2. `integrity_rid(pid)`      查进程完整性级别（用于判断 UIPI 是否挡路）；
  3. `input_blocked()`         当前前台窗口是否高到我们录不到；
  4. `relaunch_elevated()`     以管理员身份重启自身（走 ShellExecute runas）。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from typing import Optional, Tuple

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
TOKEN_INTEGRITY_LEVEL = 25

# 完整性级别 RID（SID 最后一个子授权，十六进制）
IL_LOW = 0x1000
IL_MEDIUM = 0x2000
IL_HIGH = 0x3000
IL_SYSTEM = 0x4000

_IL_NAMES = {
    IL_LOW: "低",
    IL_MEDIUM: "普通",
    IL_HIGH: "管理员",
    IL_SYSTEM: "系统",
}


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


def _kernel32():
    k = ctypes.windll.kernel32
    # 64 位下句柄是 8 字节，不声明 restype 会被截断成 int（这是经典坑）
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _open_token(pid: int):
    """打开进程令牌，返回 (proc_handle, token_handle)；失败返回 (None, None)。"""
    k = _kernel32()
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return None, None
    tok = wintypes.HANDLE()
    if not ctypes.windll.advapi32.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(tok)):
        k.CloseHandle(h)
        return None, None
    return h, tok


def is_elevated(pid: Optional[int] = None) -> bool:
    """进程是否以管理员身份运行（TokenElevation）。取不到就按「否」处理。"""
    if pid is None:
        try:
            pid = os.getpid()
        except Exception:  # noqa: BLE001
            return False
    h, tok = _open_token(pid)
    if not h:
        return False
    try:
        val = _TOKEN_ELEVATION()
        need = wintypes.DWORD(0)
        ok = ctypes.windll.advapi32.GetTokenInformation(
            tok, TOKEN_ELEVATION, ctypes.byref(val), ctypes.sizeof(val),
            ctypes.byref(need),
        )
        return bool(ok and val.TokenIsElevated)
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            _kernel32().CloseHandle(tok)
            _kernel32().CloseHandle(h)
        except Exception:  # noqa: BLE001
            pass


def integrity_rid(pid: int) -> Optional[int]:
    """进程完整性级别的 RID（0x2000=普通 / 0x3000=管理员 / 0x4000=系统）。"""
    h, tok = _open_token(pid)
    if not h:
        return None
    try:
        need = wintypes.DWORD(0)
        ctypes.windll.advapi32.GetTokenInformation(
            tok, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(need)
        )
        buf = ctypes.create_string_buffer(max(int(need.value), 64))
        if not ctypes.windll.advapi32.GetTokenInformation(
            tok, TOKEN_INTEGRITY_LEVEL, buf, need, ctypes.byref(need)
        ):
            return None
        label = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
        fn = ctypes.windll.advapi32.ConvertSidToStringSidW
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
        fn.restype = wintypes.BOOL
        sid_str = ctypes.c_wchar_p()
        if not fn(label.Label.Sid, ctypes.byref(sid_str)):
            return None
        return int(sid_str.value.rsplit("-", 1)[-1])
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            _kernel32().CloseHandle(tok)
            _kernel32().CloseHandle(h)
        except Exception:  # noqa: BLE001
            pass


def describe(rid: Optional[int]) -> str:
    if rid is None:
        return "未知"
    return _IL_NAMES.get(rid, "0x%x" % rid)


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(
        wintypes.HWND(hwnd), ctypes.byref(pid)
    )
    return int(pid.value)


def _window_title(hwnd: int) -> str:
    n = ctypes.windll.user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    ctypes.windll.user32.GetWindowTextW(wintypes.HWND(hwnd), buf, n + 1)
    return buf.value


def foreground_info() -> Tuple[int, int, str]:
    """前台窗口 (hwnd, pid, 标题)。没有前台窗口时 hwnd/pid 为 0。"""
    hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
    if not hwnd:
        return 0, 0, ""
    return hwnd, _window_pid(hwnd), _window_title(hwnd)


def input_blocked() -> Tuple[bool, str]:
    """当前前台窗口是否「高到我们录不到 / 点不进去」。

    返回 (是否被挡, 给用户看的原因)。这是预测，不是定论：
    Windows 不会告诉我们钩子有没有生效，只能靠完整性级别比对。
    """
    mine = integrity_rid(os.getpid())
    hwnd, pid, title = foreground_info()
    if not hwnd or pid in (0, os.getpid()):
        return False, ""
    theirs = integrity_rid(pid)
    if theirs is None or mine is None:
        return False, ""
    if theirs > mine:
        return True, (
            "前台程序「%s」以%s身份运行，而本工具是%s权限："
            "Windows 会拦掉跨权限的鼠标钩子与点击注入，"
            "必须让本工具也以管理员身份运行（config.json 的 request_admin）"
            % (title or "pid %d" % pid, describe(theirs), describe(mine))
        )
    return False, ""


def _self_command() -> Tuple[str, str]:
    """拼出「以管理员重启自身」所需的 (可执行文件, 参数)。

    参数里追加 `--no-elevate`：子进程看到它就不再尝试提权，杜绝
    「提权没生效 → 子进程再提权 → 无限重启」的极端情况。
    """
    if getattr(sys, "frozen", False):
        args = list(sys.argv[1:])
        exe = sys.executable
    else:
        # 源码运行：pythonw.exe + 绝对脚本路径。
        # **以 `-` 开头的参数保持原样**：`os.path.abspath("--measure-settle")`
        # 会把它变成 `D:\MHXY-Toolbox\--measure-settle`，子进程就认不出这个开关了
        # （2026-11-12 实测：测量模式就是这么丢的，2646 轮白跑）。
        args = [a if a.startswith("-") else os.path.abspath(a)
                for a in sys.argv] if sys.argv else []
        exe = sys.executable   # 源码运行：pythonw.exe + 绝对脚本路径
    args.append("--no-elevate")
    return exe, subprocess.list2cmdline(args)


def relaunch_elevated(wait: bool = False) -> Tuple[bool, str]:
    """以管理员身份重启自身，返回 (是否已拉起新实例, 说明)。

    走 ShellExecuteW 的 "runas"，因此会弹一次 UAC。用户取消时返回
    (False, "已取消管理员授权（UAC）")，调用方应降级为普通权限继续运行
    并给出提示。
    """
    try:
        exe, params = _self_command()
        rc = int(
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", exe, params, os.getcwd(), 1  # SW_SHOWNORMAL
            )
        )
        if rc > 32:
            return True, "已以管理员身份启动新实例"
        if rc == 5:      # SE_ERR_ACCESSDENIED：UAC 被取消最常见的返回码
            return False, "已取消管理员授权（UAC）"
        return False, "ShellExecute 失败，返回码 %d" % rc
    except Exception as e:  # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)
