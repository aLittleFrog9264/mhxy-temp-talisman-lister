"""按键模拟：鼠标点击录制 / 倍速回放。

需求见 docs/需求-按键模拟.md（2026-10-24 与用户逐项确认）：
  * 只录点击（左/右键按下位置 + 时间戳），不录移动与滚轮；
  * 回放把相邻点击间隔按倍速压缩，但两下之间至少保底 10ms；
  * 多显示器按「虚拟桌面」绝对坐标注入（SendInput）。

坐标空间约定（2026-10-24 第二轮实测踩坑后固定）：
  本进程被 Qt6 设为「每显示器 DPI 感知」，因此
    - 钩子回调（pynput）给的坐标      = **物理像素**；
    - Qt 控件的 mapToGlobal / geometry = **逻辑像素**（150% 缩放下差 1.5 倍）。
  任何「跨这两个世界」的比较必须先统一。绕开换算最稳的做法是直接用
  原生 `GetWindowRect(hwnd)` 取窗口矩形——DPI 感知进程拿到的就是物理像素，
  与钩子坐标天然同源（见 macro_page._excluded_rects）。
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import re
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QObject,
    QThread,
    Signal,
    Slot,
)

from hotkey import WM_HOTKEY as WM_HOTKEY_MSG
from hotkey import _MSG as _MSG_STRUCT
from logger import log
from paths import app_dir

MIN_GAP_MS = 10.0          # 相邻两次点击之间的保底间隔
TARGET_INTERVAL_MS = 60.0  # 旧口径（每一下点击的间隔），已被「单轮上限」取代
MIN_SPEED = 1              # 与界面倍速输入框的取值范围保持一致
MAX_SPEED = 1000

# ★★ 单轮时长上限（2026-11-20 用户口径）
#
# 用户原话：「所有 4*5 的宏统一可以设定多少毫秒以内播放完，这个做成可设置的，
# 我自己设置成 120ms，然后工具里面自动计算倍速」「我可能会设置大概 200 毫秒到
# 80 毫秒之间的数」。
#
# 所以判据从旧的「每一下点击 ≈ 60 毫秒」换成「**整轮 ≤ N 毫秒**」：4×5 里每一格
# 各按自己的点击数反算倍速（2 击和 5 击需要的倍速不同），但都落进同一个上限。
# 旧的 `TARGET_INTERVAL_MS` / `auto_speed()` 保留给老调用方与老测试，界面不再用它。
ROUND_TARGET_MIN_MS = 80.0
ROUND_TARGET_MAX_MS = 200.0
ROUND_TARGET_DEFAULT_MS = 120.0

# ★★ 每轮固定开销（毫秒）：不算进宏、但确实占掉一轮的时间（2026-12-14 用户）
#
# 用户原话：「5-2 的速度太慢了！！！！压到 100 毫秒以内」。
#
# 当时 5-2 的单轮上限填 100、格子显示「2 次 · 98ms」，看着已经达标 —— 但那 98ms
# 只是**宏本身**的间隔。真实播一轮还要加：
#   * 轮首页签守卫：抓一条 200×18 小图 + 一次 cvtColor（`tab_guard` 实测 3~6ms）；
#   * 两次 SendInput（每次 1~3ms，含 `FocusGuard` 的前台判断）；
#   * 循环调度 / 进度信号 ~1ms。
# 合计 6~12ms，于是 98ms 的宏实际一轮 105~110ms —— 用户感觉「就是慢」。
#
# 所以宏的预算 = 单轮上限 − 本值（`MacroPage._round_budget_ms`），留 15ms 是
# 给上面的开销留足余量（宁可宏快 3ms，也不要实际一轮超出去）。
ROUND_OVERHEAD_MS = 15.0
_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|]')

# ---------------------------------------------------------------- 摊位位置盘面
# 「摆临时符」页的 20 个格子（docs/需求-摆临时符.md）：4 列 × 5 行，
# 名字是 `行-列`——第一个数是行（上→下 1..5），第二个是列（左→右 1..4）。
# 这个口径由用户现有文件名反推并确认：`5-1`…`5-4` 都在，第二个数最大只到 4。
POSITION_ROWS = 5
POSITION_COLS = 4
_POSITION_RE = re.compile(r"^\s*([1-9])-([1-9])\s*$")


def position_name(row: int, col: int) -> str:
    """(行, 列) → 格子名，例如 (4, 4) → "4-4"。"""
    return "%d-%d" % (int(row), int(col))


def parse_position(name: str) -> Optional[Tuple[int, int]]:
    """格子名 → (行, 列)；不是 `行-列` 形式或超出盘面返回 None。

    只认 1 位数字：盘面是 5×4，`10-1` 这种不属于本页（也就不进格子），
    免得把「4-4 (2)」这类历史副本当成第 4 行第 4 列。
    """
    m = _POSITION_RE.match(str(name or ""))
    if not m:
        return None
    row, col = int(m.group(1)), int(m.group(2))
    if 1 <= row <= POSITION_ROWS and 1 <= col <= POSITION_COLS:
        return row, col
    return None


def grid_positions() -> List[Tuple[int, int]]:
    """盘面上全部 20 个 (行, 列)，按「先第一行从左到右」的顺序。"""
    return [
        (r, c)
        for r in range(1, POSITION_ROWS + 1)
        for c in range(1, POSITION_COLS + 1)
    ]


def grid_names() -> List[str]:
    """盘面上全部 20 个格子名，顺序同上。"""
    return [position_name(r, c) for r, c in grid_positions()]


def macros_dir() -> Path:
    d = app_dir() / "macros"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_filename(name: str) -> str:
    """宏名 → 文件名：去掉 Windows 非法字符。"""
    return _SAFE_NAME_RE.sub("_", (name or "").strip()) or "未命名"


# --------------------------------------------------------------------- 存储
class MacroStore:
    """宏的增删改查：每个宏一个 JSON 文件（macros\\<安全文件名>.json）。"""

    def __init__(self, directory: Optional[Path] = None):
        self.dir = Path(directory) if directory else macros_dir()

    def _path(self, name: str) -> Path:
        return self.dir / (safe_filename(name) + ".json")

    def list_macros(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not self.dir.is_dir():
            return out
        for p in sorted(self.dir.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("events"), list):
                    data["_file"] = p.name
                    out.append(data)
            except Exception:  # noqa: BLE001
                continue
        out.sort(key=lambda m: m.get("created") or "", reverse=True)
        return out

    def save(self, macro: Dict[str, Any], overwrite: bool = False) -> str:
        """保存宏，返回最终用到的名字。

        `overwrite=True` 时**同名直接覆盖**（「摆临时符」页的重录语义：
        一格一动作，`4-4` 重录就是 `4-4`，不许变成 `4-4 (2)`）；
        默认仍走 `unique_name()`，保持老行为（摆摊界面/测试都依赖它）。
        """
        name = str(macro.get("name") or "").strip() or self.default_name()
        if not overwrite:
            name = self.unique_name(name)
        macro["name"] = name
        self._path(name).write_text(
            json.dumps(macro, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        return name

    def rename(self, old: str, new: str) -> str:
        data = self.load(old)
        if data is None:
            raise FileNotFoundError(old)
        self.delete(old)
        data["name"] = (new or "").strip()
        return self.save(data)

    def delete(self, name: str) -> bool:
        p = self._path(name)
        if p.is_file():
            p.unlink()
            return True
        return False

    def load(self, name: str) -> Optional[Dict[str, Any]]:
        p = self._path(name)
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------ 辅助
    @staticmethod
    def default_name() -> str:
        return "宏 " + datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def unique_name(self, name: str) -> str:
        if not self._path(name).exists():
            return name
        base, i = name, 2
        while self._path(f"{base} ({i})").exists():
            i += 1
        return f"{base} ({i})"


# --------------------------------------------------------------------- 规划
def macro_duration_ms(events: List[Dict[str, Any]]) -> float:
    """宏的原始时长（首末事件时间差，单事件为 0）。"""
    if len(events) < 2:
        return 0.0
    return float(events[-1]["t"]) - float(events[0]["t"])


def macro_avg_gap_ms(events: List[Dict[str, Any]]) -> float:
    """相邻两次点击的**平均**间隔（单事件为 0）。

    自动倍速按这个口径算（2026-10-29 用户确认）：目标是「每一下点击」的
    间隔 ≈ 60 毫秒，而不是「整段宏持续时间」≈ 60 毫秒。两者在 2 次点击时
    恰好相同，点击数一多就差别很大（5 下整段压到 60 毫秒 = 每下 15 毫秒）。
    """
    if len(events) < 2:
        return 0.0
    return macro_duration_ms(events) / (len(events) - 1)


def auto_speed(
    events: List[Dict[str, Any]],
    target_interval_ms: float = TARGET_INTERVAL_MS,
    min_speed: int = MIN_SPEED,
    max_speed: int = MAX_SPEED,
) -> int:
    """按目标点击间隔反算倍速：speed = ceil(平均间隔 ÷ 目标间隔)。

    例（用户截图场景）：2 次点击、首末相隔 1460 毫秒 → 平均 1460 →
    ceil(1460/60) = 25 倍 → 回放间隔 58.4 毫秒。

    向上取整而不是四舍五入：宁可略快于目标，也不慢于目标
    （2026-10-29 用户选定，与他举例的 25 倍 / 58 毫秒一致）。

    返回 0 表示**无法反算**（少于 2 次点击、时长 0）——调用方应保持原值，
    不要把它当倍速 0 用。结果已按 [min_speed, max_speed] 钳制。
    """
    if len(events) < 2 or target_interval_ms <= 0:
        return 0
    avg = macro_avg_gap_ms(events)
    if avg <= 0:
        return 0
    # 减 1e-9 抵消浮点误差：24.0/1.0 这类整除不应被 ceil 抬成 25
    speed = int(math.ceil(avg / float(target_interval_ms) - 1e-9))
    return max(int(min_speed), min(int(max_speed), speed))


def min_round_ms(
    events: List[Dict[str, Any]],
    min_gap_ms: float = MIN_GAP_MS,
) -> float:
    """这一格压到极限（每一击都吃保底间隔）时的整轮时长。

    用途只有一个：告诉用户「你填的上限低于这一格的物理下限」。
    2 击 = 10ms，5 击 = 40ms——只有把上限压到 80ms 以下、而宏又有 9 击以上
    时才会真的撞上，所以正常情况下它不会拦住任何设置。
    """
    n = len(events) - 1
    return float(n) * float(min_gap_ms) if n > 0 else 0.0


def replay_total_ms(
    events: List[Dict[str, Any]],
    speed: float,
    min_gap_ms: float = MIN_GAP_MS,
) -> float:
    """按给定倍速播**一轮**的实际总时长（含 10ms 保底），与 `plan_replay` 同一规则。

    逐击求和，而不是「平均间隔 × 击数」：保底会把个别极短的间隔抬起来，
    快倍速下两者能差好几毫秒，而界面要显示的就是这个数——显示的必须等于
    真播出来的。
    """
    if len(events) < 2 or speed <= 0:
        return 0.0
    total = 0.0
    for i in range(1, len(events)):
        gap = (float(events[i]["t"]) - float(events[i - 1]["t"])) / float(speed)
        total += max(float(min_gap_ms), gap)
    return total


def auto_speed_for_round(
    events: List[Dict[str, Any]],
    target_ms: float,
    min_gap_ms: float = MIN_GAP_MS,
    min_speed: int = MIN_SPEED,
    max_speed: int = MAX_SPEED,
) -> int:
    """按「整轮 ≤ target_ms」反算倍速：返回**满足预算的最小倍速**。

    与旧的 `auto_speed()`（每击间隔口径）的区别就在约束对象：这里约束的是
    **总时长**。所以点击数越多倍速越高，4×5 里每一格各算各的，但都能落进
    用户填的那一个上限。

    做法：先按「忽略保底」解析估一个起点 `ceil(总时长 ÷ 上限)`，再用实际
    总和往上校正。保底只会让实际时长变长、绝不变短，所以只可能往上抬，
    循环几步就收敛（正常情况 0~1 步）。

    返回 0 表示**无法反算**（少于 2 次点击 / 时长为 0 / 目标非法），调用方
    应保持原值，不要当倍速 0 用。
    """
    if len(events) < 2 or target_ms <= 0:
        return 0
    dur = macro_duration_ms(events)
    if dur <= 0:
        return 0
    lo, hi = int(min_speed), int(max_speed)
    # 物理下限（每击 10ms）已经超预算：再怎么加速也就到这，别空转循环
    if min_round_ms(events, min_gap_ms) >= float(target_ms):
        return hi
    speed = max(lo, min(hi, int(math.ceil(dur / float(target_ms) - 1e-9))))
    # 保底修正：只有「按解析值算出来仍超预算」才往上抬，一步一个倍速
    while speed < hi and replay_total_ms(events, speed, min_gap_ms) > float(target_ms):
        speed += 1
    return max(lo, min(hi, speed))


def plan_replay(
    events: List[Dict[str, Any]],
    speed: float,
    count: int,
    min_gap_ms: float = MIN_GAP_MS,
) -> List[Tuple[float, str, int, int]]:
    """把宏展开成回放调度表：[(等待ms, 按钮, x, y), ...]。

    倍速规则（用户确认）：间隔 ÷ speed，但保底 min_gap_ms。
    纯函数，不产生任何真实点击，便于自动化测试。
    """
    if not events or speed <= 0 or count <= 0:
        return []
    t0 = float(events[0]["t"])
    loops: List[Tuple[float, str, int, int]] = []
    for _ in range(int(count)):
        prev = t0
        first = True
        for ev in events:
            gap = 0.0 if first else max(min_gap_ms, (float(ev["t"]) - prev) / speed)
            loops.append(
                (gap, str(ev.get("button") or "left"), int(ev["x"]), int(ev["y"]))
            )
            prev = float(ev["t"])
            first = False
    return loops


# --------------------------------------------------------------------- 注入
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_ABSOLUTE = 0x4000
_MOUSEEVENTF_VIRTUALDESK = 0x8000
_INPUT_MOUSE = 0


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _KEYBDINPUT(ctypes.Structure):
    """键盘注入结构（只用来发一个键；抢购链路 2026-11-27 起不再使用）。"""

    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
VK_ESCAPE = 0x1B


def send_key(vk: int) -> bool:
    """向**当前前台窗口**注入一次「按下 + 抬起」（只支持无修饰的单键）。

    原来是给购买确认界面「不买了」按 Esc 用的（当时判断它不依赖坐标、比点「取消」
    更稳）。**2026-11-27 起抢购链路不再调用它**：日志里 191 次现场核对，注入的 Esc
    最多只关掉过 1 次（而真人手按同一个键一按就没），游戏不认 SendInput 的按键。
    关窗已改成「点 X → 点「取消」」两击（`RushPage._close_buy_dialog`）。函数留着
    给手工排查和以后的键盘动作，**别在抢购链路里用回去**——Esc 在游戏里会关掉别的
    面板（商铺 / 摆摊都可能被关）。

    返回值必须检查：目标以管理员身份运行时，SendInput 会被 UIPI 静默丢弃
    （同 `send_click`）。
    """
    user32 = ctypes.windll.user32
    ok = True
    for flags in (0, _KEYEVENTF_KEYUP):
        inp = _INPUT(type=_INPUT_KEYBOARD)
        inp.ki = _KEYBDINPUT(int(vk), 0, flags, 0, None)
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if sent != 1:
            ok = False
            log("macro send_key 注入失败 vk=0x%02x flags=0x%04x err=%d"
                % (int(vk), flags, ctypes.get_last_error()))
    return ok


def _virtual_screen() -> Tuple[int, int, int, int]:
    """虚拟桌面 (x, y, w, h)：多显示器时覆盖所有屏幕。"""
    user32 = ctypes.windll.user32
    x = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
    y = user32.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
    w = user32.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
    h = user32.GetSystemMetrics(79)   # SM_CYVIRTUALSCREEN
    if w <= 0 or h <= 0:
        w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        x, y = 0, 0
    return x, y, w, h


# ★★ 前台闸门（2026-12-14）：全工具**唯一的注入收口**。
#
# 为什么装在 send_click 里而不是每个页面的调用点：`SendInput` 是往**当前前台
# 窗口**注入的，前台不是游戏就会点进别的窗口（2026-12-13 摆符、2026-12-14
# 全自动抢非珍都栽在这上面）。全工具 40+ 处注入（光日常页一个文件就 30 处），
# 逐个加判断必漏；收口在这里，任何页面——包括以后新加的——都自动受保护。
#
# **默认 None = 行为与旧版逐字节相同**：回归脚本把 `send_click` 整个换掉，
# 不经过这里；只有功能真的开跑（`game_focus.arm()`）才装上闸门。
# 闸门函数由 `game_focus.FocusGuard.ensure` 提供：前台是游戏就放行（一次
# GetForegroundWindow，约 1 微秒），不是就先强制切回，切不回来这一击不发。
_foreground_gate = None


def set_foreground_gate(fn) -> None:
    """装上 / 摘掉前台闸门（`game_focus.arm()` / `disarm()` 调）。"""
    global _foreground_gate
    _foreground_gate = fn


def foreground_gate_installed() -> bool:
    return _foreground_gate is not None


def send_click(button: str, x: int, y: int, move_lead_ms: float = 0.0) -> bool:
    """在屏幕绝对坐标 (x, y) 处注入一次点击（移动 + 按下 + 抬起）。

    返回是否全部注入成功。**必须检查返回值**：目标程序若以管理员身份运行，
    本进程权限不足时 SendInput 会被 UIPI 静默丢弃，不检查就完全看不出失败
    （2026-10-24 用户实测「回放点了没反应」的直接原因）。

    `move_lead_ms`（2026-11-24）：移动事件与按下事件之间插一段间隔，默认 **0 =
    与旧版逐字节相同**。给「不赶时间、但必须点中」的场合用（购买确认界面的
    关窗：点 X / 点取消）。背景是 03:23 那次「连点 X、取消 都没生效」：
    录制的购买点击九成九都能中，唯独关窗这两击历史失败率约 39%——差别就在
    前者前面已经走过好几击，鼠标早就被游戏处理过；而关窗是「移动和按下挤在
    同一帧里」，有的客户端会把这当成一次无效移动。**刷新与购买链路一律不要传
    这个参数**（每击多 10ms 会直接吃掉抢货节拍）。
    """
    gate = _foreground_gate
    if gate is not None:
        # 前台不是游戏就**不发这一击**（见上方闸门注释）。闸门自己会先尝试把
        # 游戏切回来，所以正常情况下这里几乎不会拦。
        try:
            if not gate():
                log("macro send_click 已拦截：前台不是游戏窗口，这一击不发 at (%d,%d)"
                    % (x, y))
                return False
        except Exception as e:                  # noqa: BLE001
            # 闸门自己出错就放行：宁可点（有页面自己的守卫兜着），也不要因为
            # 判据写错把整个功能打死。
            log("macro send_click 前台闸门异常（放行）: %s" % e)
    user32 = ctypes.windll.user32
    vx, vy, vw, vh = _virtual_screen()
    nx = int((x - vx) * 65535 / max(1, vw - 1))
    ny = int((y - vy) * 65535 / max(1, vh - 1))

    if button == "right":
        down, up = _MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP
    else:
        down, up = _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP

    lead = max(0.0, float(move_lead_ms or 0.0)) / 1000.0
    ok = True
    for flags in (
        _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
        down,
        up,
    ):
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.mi = _MOUSEINPUT(nx, ny, 0, flags, 0, None)
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if sent != 1:
            ok = False
            log(
                "macro send_click 注入失败 flags=0x%04x at (%d,%d) err=%d"
                % (flags, x, y, ctypes.get_last_error())
            )
        if lead and flags == (_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE
                              | _MOUSEEVENTF_VIRTUALDESK):
            time.sleep(lead)
    return ok


def _abs_move(x: int, y: int) -> bool:
    """把鼠标移到屏幕点（绝对坐标 + 虚拟桌面），与 send_click 的移动事件逐字节一致。"""
    user32 = ctypes.windll.user32
    vx, vy, vw, vh = _virtual_screen()
    nx = int((x - vx) * 65535 / max(1, vw - 1))
    ny = int((y - vy) * 65535 / max(1, vh - 1))
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(
        nx, ny, 0,
        _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
        0, None,
    )
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1


def send_wheel(delta: int, x: Optional[int] = None, y: Optional[int] = None) -> bool:
    """在 (x, y) 上滚一格（delta < 0 向下，一格 120）。

    与 `send_click` **同一套 SendInput**，只是标志位换成 MOUSEEVENTF_WHEEL、
    滚动量塞进 mouseData——不是新的注入通道。x/y 省略就原地滚。
    """
    ok = True
    if x is not None and y is not None:
        ok = _abs_move(int(x), int(y))
        time.sleep(0.02)
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(0, 0, int(delta) & 0xFFFFFFFF, _MOUSEEVENTF_WHEEL, 0, None)
    if ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) != 1:
        ok = False
    if not ok:
        log(
            "macro send_wheel 注入失败 delta=%d at (%s,%s) err=%d"
            % (int(delta), x, y, ctypes.get_last_error())
        )
    return ok


def send_drag(
    x1: int, y1: int, x2: int, y2: int, steps: int = 10, step_ms: float = 12.0
) -> bool:
    """按住左键从 (x1,y1) 拖到 (x2,y2)：移动 → 按下 → 分段移动 → 抬起。

    同样只是把 `send_click` 的三个事件拆开铺开，没有新的注入方式。
    用在「列表滑不动滚轮」时手动拖着滑。
    """
    steps = max(2, int(steps))
    ok = _abs_move(int(x1), int(y1))
    time.sleep(0.05)
    for flags in (_MOUSEEVENTF_LEFTDOWN,):
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.mi = _MOUSEINPUT(0, 0, 0, flags, 0, None)
        if ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) != 1:
            ok = False
    for i in range(1, steps + 1):
        _abs_move(
            int(round(x1 + (x2 - x1) * i / steps)),
            int(round(y1 + (y2 - y1) * i / steps)),
        )
        time.sleep(max(0.0, step_ms / 1000.0))
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTUP, 0, None)
    if ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) != 1:
        ok = False
    if not ok:
        log("macro send_drag 注入失败 (%d,%d)->(%d,%d)" % (x1, y1, x2, y2))
    return ok


# --------------------------------------------------------------------- 录制
def point_in_own_window(x: int, y: int, pid: Optional[int] = None) -> bool:
    """屏幕点 (x, y) 的最上层窗口是否属于本进程（即「点到了本程序自己的窗口」）。

    为什么不用「窗口矩形包含点」来判断：矩形**没有遮挡关系**。
    实测本程序主窗口 (505,210)-(2057,1286) 几乎覆盖整个游戏窗口
    (212,205)-(2139,1346)，一旦主窗口被游戏压在后面，游戏里的点击按矩形
    判断会全部命中「自身窗口」而被误排除——正好复现用户报的
    「点了一堆却一条没录到」。WindowFromPoint 是命中测试，天然带 z 序。
    """
    try:
        user32 = ctypes.windll.user32
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not hwnd:
            return False
        root = user32.GetAncestor(hwnd, 2) or hwnd      # GA_ROOT=2：取顶层窗口
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(
            wintypes.HWND(root), ctypes.byref(wpid)
        )
        me = os.getpid() if pid is None else int(pid)
        return int(wpid.value) == int(me)
    except Exception:  # noqa: BLE001
        return False


def own_window_skip(x: int, y: int) -> bool:
    """录制开关：点在「本程序自己的窗口」上就跳过（默认策略）。"""
    return point_in_own_window(x, y)


# ------------------------------------------------------- 目标窗口 / 相对坐标
# 背景（2026-10-24 用户反馈）：宏原本只存「屏幕绝对坐标」，游戏窗口一拖动，
# 同一个屏幕点就落到游戏里别的位置，整段宏错位。解决办法是把坐标存成
# 「相对目标窗口客户区左上角的偏移」，回放时按窗口当前位置重算。
# 旧宏没有 rx/ry，仍按绝对坐标播（向后兼容）。

def _proc_exe(pid: int, cache: Optional[Dict[int, str]] = None) -> str:
    """pid → 可执行文件名（小写，如 mytabctrl_x64r.exe）。"""
    pid = int(pid)
    if cache is not None and pid in cache:
        return cache[pid]
    name = ""
    try:
        kernel32 = ctypes.windll.kernel32
        h = kernel32.OpenProcess(0x1000, False, pid)      # QUERY_LIMITED_INFORMATION
        if h:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(
                    ctypes.c_void_p(h), 0, buf, ctypes.byref(size)
                ):
                    name = os.path.basename(buf.value)
            finally:
                kernel32.CloseHandle(ctypes.c_void_p(h))
    except Exception:  # noqa: BLE001
        name = ""
    name = name.lower()
    if cache is not None:
        cache[pid] = name
    return name


def client_rect_screen(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """窗口客户区在屏幕上的**物理像素**矩形 (x0, y0, x1, y1)。"""
    try:
        user32 = ctypes.windll.user32
        rc = wintypes.RECT()
        if not user32.GetClientRect(wintypes.HWND(int(hwnd)), ctypes.byref(rc)):
            return None
        pt = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(wintypes.HWND(int(hwnd)), ctypes.byref(pt)):
            return None
        return (pt.x, pt.y, pt.x + rc.right, pt.y + rc.bottom)
    except Exception:  # noqa: BLE001
        return None


def window_at(x: int, y: int) -> Optional[int]:
    """屏幕点所在的顶层窗口句柄（带 z 序，取根窗口）。"""
    try:
        user32 = ctypes.windll.user32
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not hwnd:
            return None
        root = user32.GetAncestor(hwnd, 2) or hwnd      # GA_ROOT
        return int(root)
    except Exception:  # noqa: BLE001
        return None


def bring_to_front(hwnd: int) -> bool:
    """把窗口提到最前并给它前台焦点。返回是否真的到前台了。

    用户 2026-11-14 要求：「点了 + 号直接把游戏窗口调用到屏幕最前端」——
    录价必须在游戏画面上读字，工具窗口挡着就等于让他每次自己按 Alt+Tab。

    为什么不能直接 `SetForegroundWindow`：Windows 只允许「当前前台进程」抢焦点，
    后台进程调用会被静默忽略（最多在任务栏闪一下）。标准做法是先
    `AttachThreadInput` 把自己的输入队列挂到前台线程上，再抢，抢完立刻摘下。
    **这里只切焦点，不注入任何鼠标/键盘事件**——AGENTS.md 的红线不受影响。
    """
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = int(hwnd or 0)
        if not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
            return False
        if user32.IsIconic(wintypes.HWND(hwnd)):
            user32.ShowWindow(wintypes.HWND(hwnd), 9)      # SW_RESTORE
        if int(user32.GetForegroundWindow() or 0) == hwnd:
            return True
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg = int(user32.GetForegroundWindow() or 0)
        fg_tid = int(user32.GetWindowThreadProcessId(wintypes.HWND(fg), None)) if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(wintypes.HWND(hwnd))
            user32.SetForegroundWindow(wintypes.HWND(hwnd))
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return int(user32.GetForegroundWindow() or 0) == hwnd
    except Exception as e:                       # noqa: BLE001
        log("bring_to_front failed: %s" % e)
        return False


def bring_target_to_front(target: Dict[str, Any], exe_cache=None) -> bool:
    """按指纹找到目标窗口并置前（游戏重开/拖动后仍能找到）。"""
    found = find_target_window(dict(target or {}), exe_cache)
    if not found:
        return False
    return bring_to_front(int(found["hwnd"]))


def is_foreground(hwnd: int) -> bool:
    """这个窗口此刻是不是前台窗口（`send_click` 是往当前前台注入的）。

    2026-12-13 用户报障：「打开很多窗口的时候，点了摆符里面的格子，工具并没有把
    游戏调用到前台，上上次就点到了其他窗口里面」。所以开摆前（页面侧）和每轮点击前
    （回放线程）都要问一次这个。
    """
    try:
        if not hwnd:
            return False
        return int(ctypes.windll.user32.GetForegroundWindow() or 0) == int(hwnd)
    except Exception:                            # noqa: BLE001
        return False


def window_rect_screen(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """窗口**外框**在屏幕上的物理像素矩形 (x0, y0, x1, y1)，含标题栏与边框。

    与 client_rect_screen 的区别：那个只到客户区（纯画面），这个含边框——
    截图留档用这个（用户 2026-11-09 要求「含标题栏与边框」，一眼能认出是哪个窗口）。
    """
    try:
        rc = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rc)):
            return None
        if rc.right <= rc.left or rc.bottom <= rc.top:
            return None
        return (rc.left, rc.top, rc.right, rc.bottom)
    except Exception:  # noqa: BLE001
        return None


def window_fingerprint(x: int, y: int, exe_cache=None) -> Optional[Dict[str, Any]]:
    """屏幕点 (x, y) 所属顶层窗口的「指纹」，录制时用来记住点的是哪个窗口。

    只存**拖动后仍然可靠**的字段：进程名 + 窗口类名（标题会随游戏状态变，
    只作参考）。外加当时的窗口矩形与客户区矩形，用来做尺寸比对。
    """
    hwnd = window_at(x, y)
    if not hwnd:
        return None
    return fingerprint_of(hwnd, exe_cache)


def fingerprint_of(hwnd: int, exe_cache=None) -> Optional[Dict[str, Any]]:
    """由窗口句柄直接生成指纹（结构同 window_fingerprint）。

    2026-11-09 新增：截图留档要「像 OBS 那样选窗口」，选中时拿到的是句柄，
    不是屏幕坐标，所以需要这个不依赖坐标的入口。
    """
    if not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(wintypes.HWND(hwnd), cls, 256)
        n = user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
        title = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(wintypes.HWND(hwnd), title, n + 1)
        rect = wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
        client = client_rect_screen(hwnd)
        return {
            "hwnd": hwnd,
            "pid": int(pid.value),
            "exe": _proc_exe(int(pid.value), exe_cache),
            "cls": cls.value or "",
            "title": title.value or "",
            "rect": [rect.left, rect.top, rect.right, rect.bottom],
            "client": list(client) if client else None,
        }
    except Exception:  # noqa: BLE001
        return None


def find_target_window(
    target: Dict[str, Any], exe_cache=None
) -> Optional[Dict[str, Any]]:
    """按指纹找到当前的目标窗口（拖动/改窗口大小后仍能找到）。

    匹配以 exe + 窗口类名为准；多个候选时优先：未最小化、客户区尺寸接近
    录制时、标题一致。找不到返回 None（调用方退化为绝对坐标并提示）。
    """
    want_exe = str(target.get("exe") or "").lower()
    want_cls = str(target.get("cls") or "")
    if not want_exe and not want_cls:
        return None
    rec_client = target.get("client") or [0, 0, 0, 0]
    rec_w = max(1, int(rec_client[2]) - int(rec_client[0]))
    rec_h = max(1, int(rec_client[3]) - int(rec_client[1]))
    want_title = str(target.get("title") or "")

    best = None
    best_score = -1e9

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):  # noqa: N803
        nonlocal best, best_score
        try:
            user32 = ctypes.windll.user32
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = _proc_exe(int(pid.value), exe_cache)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if want_exe and exe != want_exe:
                return True
            if want_cls and cls.value != want_cls:
                return True
            score = 0.0
            if user32.IsIconic(hwnd):
                score -= 1000          # 最小化的游戏窗口点了也白点
            client = client_rect_screen(int(hwnd))
            if client:
                w = max(1, client[2] - client[0])
                h = max(1, client[3] - client[1])
                # 尺寸越接近录制时越好（换个分辨率也不会挑错窗口）
                score -= abs(w - rec_w) / max(1.0, rec_w) * 100
                score -= abs(h - rec_h) / max(1.0, rec_h) * 100
            if want_title:
                n = user32.GetWindowTextLengthW(hwnd)
                b = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, b, n + 1)
                if b.value == want_title:
                    score += 30
            if score > best_score:
                best_score, best = score, (int(hwnd), client)
        except Exception:  # noqa: BLE001
            pass
        return True

    try:
        ctypes.windll.user32.EnumWindows(_cb, 0)
    except Exception:  # noqa: BLE001
        return None
    if best is None:
        return None
    hwnd, client = best
    if client is None:
        client = client_rect_screen(hwnd)
    # 客户区小得不像游戏主窗口（2026-11-15 实测：同进程里有个 237×39 的辅助窗口，
    # 游戏最小化时它成了唯一候选被选中，于是标定/抓帧全错、点击还往别处打）。
    # 宁可返回 None 让调用方提示「把窗口还原」，也不要拿这种窗口去点。
    if client:
        w = int(client[2]) - int(client[0])
        h = int(client[3]) - int(client[1])
        if w < 400 or h < 300:
            log("find_target_window: 客户区只有 %d×%d，按「窗口不可用」处理" % (w, h))
            return None
    return {"hwnd": hwnd, "client": client}


def list_windows(exe_cache=None) -> List[Dict[str, Any]]:
    """当前所有「可见、未最小化、有标题」的顶层窗口。

    给「选取截图窗口」对话框用（用户 2026-11-09 要求「像 OBS 那样直接选取窗口」）。
    按标题排序，去掉桌面/任务栏这类没有意义的系统窗口。
    """
    out: List[Dict[str, Any]] = []
    skip_cls = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):  # noqa: N803
        try:
            user32 = ctypes.windll.user32
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True                 # 最小化的窗口截出来是黑的，不列
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True                 # 无标题的多是内部辅助窗口
            title = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, title, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if cls.value in skip_cls:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append(
                {
                    "hwnd": int(hwnd),
                    "title": title.value or "",
                    "cls": cls.value or "",
                    "exe": _proc_exe(int(pid.value), exe_cache),
                    "rect": list(window_rect_screen(int(hwnd)) or ()),
                }
            )
        except Exception:  # noqa: BLE001
            pass
        return True

    try:
        ctypes.windll.user32.EnumWindows(_cb, 0)
    except Exception:  # noqa: BLE001
        return []
    out.sort(key=lambda w: (str(w.get("title") or "").lower(), str(w.get("exe") or "")))
    return out


def _scene_w(rect) -> int:
    """客户区 → 游戏画面区宽度（像素）；拿不到就返回 0。

    2026-12-05：侧边聊天面板会把客户区横向撑宽 25%，而录制点的 x 是「离
    客户区左沿的像素」。换算时必须按**画面区**宽度比缩，否则旧宏在新窗口
    （面板开着）里整体右移，点刷新会点到聊天面板上。
    """
    try:
        from auto_region import scene_width

        return int(scene_width(tuple(int(v) for v in rect)))
    except Exception:                              # noqa: BLE001
        return 0


def relocate_events(
    events: List[Dict[str, Any]],
    rec_client: Tuple[int, int, int, int],
    cur_client: Tuple[int, int, int, int],
) -> Tuple[List[Dict[str, Any]], bool]:
    """把「相对录制时客户区」的偏移换算成「当前窗口下的屏幕坐标」。

    纯函数（不碰任何 win32），便于测试。规则：
      * 坐标按**画面区比例**归一：录制偏移相对录制时的画面区（扣掉标签栏），
        回放时映射到当前画面区——16:9 带标签栏（1920×1136 → 画面 1080）与
        不带标签栏（1920×1080）互相切换都能对上；侧边聊天面板撑宽客户区时
        仍按画面区宽度缩，不会整体右移；
      * 画面区尺寸没变（±2px）→ 只做平移，精度 1:1；
      * 变了 → 横纵都按画面区比例缩放；两边同为 16:9 或同为 4:3 时等价于
        该比例基准的坐标换算（16:9 带标签栏与旧口径逐像素一致）。
    没有 rx/ry 的事件（旧宏）原样返回；**跨比例**（16:9 ↔ 4:3）不能等比套用
    （见 lister_geom：格距 96→120），原样返回 False 由上层合成/拦截。
    2026-12-21 起 4:3 也已标定（摆符）；9:16 等未标定比例仍原样返回。
    """
    import scene_geom

    rs = scene_geom.detect_scene(rec_client)
    cs = scene_geom.detect_scene(cur_client)
    if (
        rs is None
        or cs is None
        or not scene_geom.supports_lister(rs)
        or not scene_geom.supports_lister(cs)
        or rs.mode != cs.mode
    ):
        return [dict(e) for e in (events or ())], False

    rl, rt, _rr, _rb = (int(v) for v in rec_client)
    rsw = float(max(1, rs.width))
    rsh = float(max(1, rs.height))
    csw = float(max(1, cs.width))
    csh = float(max(1, cs.height))
    same_size = abs(rsw - csw) <= 2 and abs(rsh - csh) <= 2
    # 画面区相对客户区左上角的偏移：x 一般为 0；y 为标签栏高度（0 = 无标签栏）
    rec_dx = float(rs.rect[0] - rl)
    rec_dy = float(rs.rect[1] - rt)
    cur_x0 = float(cs.rect[0])
    cur_y0 = float(cs.rect[1])

    out: List[Dict[str, Any]] = []
    for ev in events or ():
        if "rx" not in ev or "ry" not in ev:
            out.append(dict(ev))
            continue
        moved = dict(ev)
        fx = (float(ev["rx"]) - rec_dx) / rsw
        fy = (float(ev["ry"]) - rec_dy) / rsh
        moved["x"] = int(round(cur_x0 + fx * csw))
        moved["y"] = int(round(cur_y0 + fy * csh))
        out.append(moved)
    return out, (not same_size)


class CrossModeError(Exception):
    """跨画面比例回放一个无法安全换算的宏（不是标准「行-列」两击宏）。"""


def resolve_events_for_replay(
    events: List[Dict[str, Any]],
    target: Optional[Dict[str, Any]],
    slot_name: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """回放前把事件坐标对到「目标窗口现在的位置」，返回 (事件, 提示文案)。

    - 同比例（同为 16:9 或同为 4:3）：按画面区比例平移/缩放（`relocate_events`）；
    - 跨比例且是标准「行-列」两击宏（`slot_name` 如 `4-4`，摆临时符专用）：
      不缩放旧坐标，而是按当前比例的标定（格中心 → 上架按钮中心）重新合成两次点击；
    - 跨比例但不是标准两击宏：抛 `CrossModeError`，由摆符页明确拒绝开摆
      （绝不把 16:9 的坐标直接点到 4:3 界面上）；
      其它功能（不传 `slot_name`）保持老口径：退回原绝对坐标并给出说明，不抛异常。
    找不到窗口/旧宏缺窗口信息时退回原绝对坐标并给出说明。
    """
    if not events:
        return [], ""
    if not target or not target.get("client"):
        if any("rx" in e for e in events):
            return [dict(e) for e in events], "本宏缺少窗口信息，按原始屏幕坐标回放"
        return [dict(e) for e in events], ""
    if not any("rx" in e for e in events):
        return [dict(e) for e in events], ""

    found = find_target_window(target)
    if (not found or not found.get("client")) and slot_name:
        # 摆符：指纹对不上（换号 / 游戏更新改了窗口类）→ 退一步自动认游戏窗口。
        # 预置/已录宏按「格子名 + 当前画面比例」换算，只要认出当前游戏窗口就能算对。
        try:
            import charm_auto

            fp = charm_auto.auto_game_target()
            if fp:
                found = find_target_window(fp)
        except Exception:                        # noqa: BLE001
            found = None
    if not found or not found.get("client"):
        if slot_name and parse_position(slot_name):
            raise CrossModeError("没找到游戏窗口，无法按当前窗口换算这一格的点击位置")
        return (
            [dict(e) for e in events],
            "未找到录制时的窗口（%s），按原始屏幕坐标回放，可能错位"
            % (target.get("exe") or target.get("title") or "未知"),
        )
    import scene_geom

    cur_scene = scene_geom.detect_scene(found["client"])
    if not scene_geom.supports_lister(cur_scene):
        return (
            [dict(e) for e in events],
            "当前窗口画面比例未标定（%s），按原始坐标回放可能错位"
            % (cur_scene.mode if cur_scene else "未知比例"),
        )
    rec_scene = scene_geom.detect_scene(target.get("client"))
    if (
        rec_scene is not None
        and scene_geom.supports_lister(rec_scene)
        and rec_scene.mode != cur_scene.mode
    ):
        pos = parse_position(slot_name) if slot_name else None
        if pos and len(events) == 2:
            import lister_geom

            out = lister_geom.synth_slot_events(events, pos, cur_scene)
            return out, "已按 %s 布局换算这一格（格中心 + 上架按钮）" % cur_scene.mode
        if not slot_name:
            return (
                [dict(e) for e in events],
                "录制于 %s 窗口、当前是 %s 窗口，比例不同无法直接换算，"
                "按原始坐标回放可能错位" % (rec_scene.mode, cur_scene.mode),
            )
        raise CrossModeError(
            "这一格不是标准两击宏（录制于 %s 窗口），当前是 %s 窗口，"
            "请右键这一格「重新录制」后再摆"
            % (rec_scene.mode, cur_scene.mode)
        )
    out, scaled = relocate_events(events, target["client"], found["client"])
    if scaled:
        return out, "目标窗口尺寸与录制时不同，已按画面区比例换算（可能有偏差）"
    return out, ""


class ClickRecorder:
    """pynput 鼠标监听：只记录左/右键「按下」事件的坐标与时间戳。

    skip：可选的 (x, y) -> bool 判定，返回 True 表示这次点击不入宏。
    默认 `own_window_skip`——按窗口归属（带 z 序）排除本程序自身的点击，
    避免「开始/结束录制」按钮把自己录进宏。

    统计字段（用于「点了一堆却一条没录到」的排障）：
      seen    钩子回调里看到的按下次数（含被排除的）
      skipped 因落在自身窗口而被排除的次数
    seen==0 基本可以断定是权限问题：目标程序以管理员运行，本进程不是。
    """

    def __init__(self, excluded: Optional[Callable[[int, int], bool]] = None):
        self.events: List[Dict[str, Any]] = []
        self.seen = 0
        self.skipped = 0
        self._listener = None
        self._t0 = 0.0
        self._skip = excluded or own_window_skip
        self.error = ""      # 监听线程启动失败时的原因
        # 目标窗口指纹（录制期间第一条属于外部窗口的点击决定），
        # 存进宏之后，回放时才能跟着窗口位置走
        self.target: Optional[Dict[str, Any]] = None
        self._exe_cache: Dict[int, str] = {}   # pid → exe，避免每次点击都查进程

    @property
    def running(self) -> bool:
        return self._listener is not None

    def _on_click(self, x, y, button, pressed) -> None:
        if not pressed:
            return
        self.seen += 1
        try:
            if self._skip(int(x), int(y)):
                self.skipped += 1
                return
        except Exception:  # noqa: BLE001
            pass
        btn = "right" if str(button).endswith("right") else "left"
        ev: Dict[str, Any] = {
            "t": int((time.monotonic() - self._t0) * 1000),
            "button": btn,
            "x": int(x),
            "y": int(y),
        }
        # 记下「相对目标窗口客户区」的偏移：窗口被拖动后仍能算回正确位置。
        # 第一条点击所在的非自身窗口即认定为该宏的目标窗口。
        try:
            info = window_fingerprint(int(x), int(y), self._exe_cache)
            if info and info.get("client"):
                if self.target is None and info["pid"] != os.getpid():
                    self.target = {
                        k: info[k] for k in ("exe", "cls", "title", "rect", "client")
                    }
                base = self.target or info
                rec_client = base.get("client") or info["client"]
                ev["rx"] = int(x) - int(rec_client[0])
                ev["ry"] = int(y) - int(rec_client[1])
        except Exception:  # noqa: BLE001
            pass
        self.events.append(ev)

    def start(self) -> None:
        if self.running:
            return
        from pynput import mouse

        self.events = []
        self.seen = 0
        self.skipped = 0
        self.target = None
        self._exe_cache = {}
        self.error = ""
        self._t0 = time.monotonic()
        try:
            self._listener = mouse.Listener(on_click=self._on_click)
            self._listener.daemon = True
            self._listener.start()
        except Exception as e:  # noqa: BLE001
            self._listener = None
            self.error = "%s: %s" % (type(e).__name__, e)
            log("macro recorder 启动失败: %s" % self.error)
            return
        # 监听线程若装钩子失败会立刻退出，此时界面只会显示「已录 0 次」，
        # 用户完全无从判断。这里主动探一下线程活性，把失败暴露出来。
        time.sleep(0.05)
        if not self._listener.is_alive():
            self.error = "鼠标钩子安装失败（监听线程已退出）"
            log("macro recorder 线程未存活: %s" % self.error)
            self._listener = None

    def stop(self) -> List[Dict[str, Any]]:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:  # noqa: BLE001
                pass
            self._listener = None
        log(
            "macro recorder stop: seen=%d skipped=%d recorded=%d"
            % (self.seen, self.skipped, len(self.events))
        )
        return self.events


# --------------------------------------------------------------------- 回放
# ★★ 页签守卫（v1.12.2，2026-12-09 用户改口径 + 追加「卡死就停」）
#
# 摆符第 2 击「上架」的落点与底栏「召唤灵」页签是同一批像素（用户实拍实测）：
# 弹窗盖着时它是「上架」，弹窗没画出来（游戏卡一下 / 上一轮已关掉）时同一击就
# 切成召唤灵，游戏随即取消这次上架，工具还会继续在召唤灵页上往下瞎点。
#
# 用户 2026-12-09 的口径：**不要勾选框、不要响铃、不要警告框**，工具自己判断：
#   · 每轮开头认一次页签，是「道具」→ 照常点；
#   · 是「召唤灵 / 外观」→ 先点回「道具」，这一轮剩下的点击作废，下一轮接着摆；
#   · 认不出（窗口找不到 / 画面被挡）→ 不改、不停，按旧节奏照点。
# 一直摆不进去（时间窗内反复跑偏，见 `_recover`）→ **也只提醒、不停手**
# （2026-12-13 22:4x 用户：只有「摊位满」才许停，紧急刹车只有 F11）。
# 卡死的典型形态是**周期性**的：落点那一格已经没有道具 → 点空 → 第 2 击切页签 →
# 点回 → 又点空……所以判据必须是「窗口内跑偏次数」，不能是「连续跑偏次数」，
# 更不能一读到「道具」就清零（那样永远数不满）。
#
# 回放线程不能自己抓图（grabWindow 只能主线程），所以由回放线程发
# `probe_request`、主线程抓那一小条底栏后回 `submit_probe`（一次往返 5~15ms）。
STATE_UNKNOWN = "unknown"    # 认不出（窗口找不到 / 主线程没回话）
TAB_ITEM = "道具"            # 摆符必须停在的页签
TAB_OFF = ("召唤灵", "外观")  # 跑偏到这几页就得先点回「道具」

# 守卫内部节奏（用户不再有任何开关）
GUARD_TAB_TIMEOUT_MS = 400   # 页签判据是一次 200×18 小图抓取，给宽一点
GUARD_FLAP_WINDOW_S = 20.0   # 「一直跑偏」的观察窗：只用于日志/状态栏提醒，**不停手**
GUARD_FLAP_MAX = 3           # 窗口内跑偏这么多次就提醒一句（正常一趟一次都不会有）
GUARD_SETTLE_MS = 140        # 点完「道具」等页面切回来

# ★ 2026-12-13 用户定死：「只有 8/8 和 16/16 才允许停止播放摆符动作！其他的都不停！
#   紧急刹车只有 F11！」另外「不需要工具认识这个按钮」——所以本模块里**没有**
#   「上架/下架」按钮判据了（`listing_button.py` 已删）：轮尾那一击照原坐标发，
#   不停、不拦。唯一会自动停播的是页面侧的「摊位已摆满」。保存这段历史只为说明
#   为什么这里看起来比 v1.13 少了东西，**不要再把按钮探针加回来**。


class MacroPlayer(QThread):
    """按调度表回放点击（独立线程，UI 不卡）。

    2026-12-09 起多一层「页签守卫」（`guards`，见 docs/需求-摆符页签守卫.md）：
    每轮开头看一眼底栏选中的是哪个页签，跑到「召唤灵 / 外观」就先点回「道具」，
    这一轮作废、下一轮接着摆（永不停播）。`guards=None` 时行为与 v1.11.1 一致。
    """

    progress = Signal(int, int)          # (已完成点击数, 总点击数)
    finished_play = Signal(bool, int)    # (是否完整播完, 注入失败次数)
    probe_request = Signal(int, str)     # (序号, 问什么)：请主线程看一眼游戏界面
    anomaly = Signal(str, str)           # ("tab" 已点回「道具」, 一句话)

    def __init__(
        self,
        schedule: List[Tuple[float, str, int, int]],
        parent=None,
        warmup_ms: int = 0,
        loop: bool = False,
        round_clicks: int = 0,
        guards: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(parent)
        self._schedule = schedule
        self._stop = False
        self._warmup_ms = max(0, int(warmup_ms))
        # loop=True：一轮播完立刻从头再来，直到 stop_play()（用户勾「∞ 无限循环」）。
        # 进度信号里 total 传 0 表示「总数未知」。
        self.loop = bool(loop)
        self.failures = 0      # SendInput 被系统拒绝的次数（权限/前台变化时会出现）
        # 一轮有几击（用来认出「轮首」与「最后一击」）；0 = 不知道，守卫不启用
        self._round_clicks = max(0, int(round_clicks))
        self._guard_cfg: Dict[str, Any] = dict(guards or {})
        self._guard_on = bool(self._guard_cfg.get("enabled"))
        self._recover_times: List[float] = []   # 最近几次点回「道具」的时刻
        self._flap_log_at = 0.0                 # 「一直跑偏」提醒的限流（只提醒不停手）
        self._no_recover_logged = False         # 「算不出道具页签落点」只记一次
        self._skip_round = False    # 刚点回「道具」→ 这一轮剩下的点击作废
        # 探针往返：序号防迟到回话（主线程忙时旧回话会晚到）
        self._probe_seq = 0
        self._probe_reply = ""
        self._probe_event = threading.Event()
        self._blind_logged = False  # 「认不出页签」只记一次日志，别刷屏
        # 前台守卫（2026-12-13）：点击是往**当前前台**注入的，前台不是游戏窗口时
        # 这一轮整轮不发，免得点进别的窗口。0 = 没拿到窗口句柄，守卫不启用。
        self._hwnd = int(self._guard_cfg.get("hwnd") or 0)
        self._fg_warn_at = 0.0

    def stop_play(self) -> None:
        self._stop = True

    # ------------------------------------------------------- 守卫：探针往返
    def submit_probe(self, seq: int, state: str) -> None:
        """主线程回话。序号不匹配的回话直接丢（与本项目别处的序号约定一致）。"""
        try:
            if int(seq) != self._probe_seq:
                return
        except (TypeError, ValueError):
            return
        self._probe_reply = str(state or "")
        self._probe_event.set()

    def _ask(self, timeout_ms: int = GUARD_TAB_TIMEOUT_MS) -> str:
        """问一次主线程「底栏选中的是哪个页签」，返回 "道具" / "召唤灵" / ""（认不出）。"""
        if not self._guard_on:
            return ""
        self._probe_seq += 1
        self._probe_reply = ""
        self._probe_event.clear()
        self.probe_request.emit(self._probe_seq, "tab")
        if not self._probe_event.wait(max(0.02, timeout_ms / 1000.0)):
            return ""
        return self._probe_reply or ""

    def _recover(self, tab: str) -> bool:
        """点回「道具」页签，并让这一轮剩下的点击作废。返回 False = 这一轮别点了。

        **「摆不进去」的判据是时间窗，不是连续次数**（2026-12-09 21:39 用户报障：
        「极端情况会一直点这个缝隙，点不到具体的道具」）。
        那种卡死是**周期性**的：道具列表那一格已经没有道具 → 第 1 击点空 →
        没有上架弹窗 → 第 2 击落在页签行 → 切到「召唤灵」→ 下一轮照例点回「道具」
        → 再点空……每轮的「点回」都成功，所以「连续几次点不回」永远数不满。

        ★ 2026-12-13 22:4x 用户定死口径：「只有 8/8 和 16/16 才允许停止播放摆符动作！
        其他的都不停！紧急刹车只有 F11！」→ 这里**不再停手**：
          * 跑到别页签 → 照旧点回「道具」，一直点；
          * 20 秒内点回超过 3 次 → 只写一条 `macro guard flap: 一直跑偏` 的日志 +
            状态栏提醒，继续摆；
          * 连「道具」页签落点都算不出来 → 记一次日志，这一轮不点，下一轮接着来。
        要停只有两条：摊位满（页面侧 `_on_stall_full`）和 F11。
        """
        point = self._guard_cfg.get("recover")
        if not point:
            # 算不出「道具」页签落点：这一轮**一击都不发**（此时继续点只会乱点），
            # 但也不停播 —— 下一轮接着判（2026-12-13 口径：只有摆满和 F11 能停）。
            self._skip_round = True
            if not self._no_recover_logged:
                self._no_recover_logged = True
                log("macro guard: 定位不到「道具」页签落点，跑偏时不回弹也不停手（按 F11 停）")
            return False
        now = time.monotonic()
        window = max(1.0, float(
            self._guard_cfg.get("flap_window_s", GUARD_FLAP_WINDOW_S)
        ))
        limit = max(1, int(self._guard_cfg.get("flap_max", GUARD_FLAP_MAX)))
        self._recover_times = [t for t in self._recover_times if now - t < window]
        if len(self._recover_times) >= limit and now - self._flap_log_at >= 10.0:
            # 只提醒，不停（2026-12-13 口径）。10 秒最多一条，别刷屏。
            self._flap_log_at = now
            log("macro guard flap: %d 秒内 %d 次跑到别的页签、一直摆不进去 —— "
                "继续点回「道具」，不停手（要停请按 F11）"
                % (int(window), len(self._recover_times)))
            self.anomaly.emit(
                "tab", "一直跑到别的页签（这格可能没道具了），仍在继续，按 F11 可停")
        self._recover_times.append(now)
        self._skip_round = True         # 点回「道具」后，这一轮的落点全按旧页签算的
        self.anomaly.emit("tab", "跑到「%s」页签，已点回「道具」" % tab)
        log("macro guard recover: %s -> click %s,%s (#%d in %.0fs)"
            % (tab, point[0], point[1], len(self._recover_times), window))
        try:
            send_click("left", int(point[0]), int(point[1]))
        except Exception as e:                   # noqa: BLE001
            log("macro guard recover failed: %s" % e)
        time.sleep(max(0.0, float(self._guard_cfg.get("settle_ms", GUARD_SETTLE_MS)) / 1000.0))
        return not self._stop

    def _gate(self, index: int, rn: int) -> bool:
        """这一击可以发吗？(index = 调度表下标, rn = 一轮几击)"""
        if not self._guard_on or rn < 2:
            return True
        pos = index % rn
        if pos == 0:
            self._skip_round = False    # 新一轮：上一轮的「整轮作废」到此为止
        # ★ 前台守卫（2026-12-13 用户报障：「打开很多窗口的时候，点了摆符里面的格子，
        #   工具并没有把游戏调用到前台，上上次就点到了其他窗口里面」）：
        #   `send_click` 往**当前前台**注入，前台不是游戏窗口时整轮一击都不发，下一轮
        #   再看。按 22:4x 口径，这种瞬时状态只跳过、**不停播**（要停按 F11）。
        if self._hwnd and not is_foreground(self._hwnd):
            self._skip_round = True
            now = time.monotonic()
            if now - self._fg_warn_at >= 10.0:
                self._fg_warn_at = now
                log("macro guard focus: 前台不是游戏窗口，这一轮不发点击（切回游戏就继续）")
                self.anomaly.emit(
                    "fg", "前台不是游戏窗口，已暂停点击；切回游戏就继续（按 F11 可停）")
            return False
        if pos == rn - 1:
            # ★ 轮尾那一击 = 弹窗底部那颗按钮，**照原坐标直接发**：工具不看它写的是
            #   「本服上架」还是「下架」（2026-12-13 用户：「不需要工具认识这个按钮」），
            #   也绝不为它停播 —— 唯一会自动停播的只有「摊位已摆满」。
            return not self._skip_round
        if pos != 0:
            return not self._skip_round
        # ---- 轮首：先认清底栏停在哪个页签，再决定这一轮点不点
        tab = self._ask(
            int(self._guard_cfg.get("tab_timeout_ms", GUARD_TAB_TIMEOUT_MS)),
        )
        if tab == TAB_ITEM:
            # 停在「道具」上 = 这一轮正常。**注意：这里不重置「跑偏次数」** ——
            # 「点空 → 切页签 → 点回 → 又点空」每轮都读得到「道具」，
            # 一旦重置就永远停不下来（2026-12-09 用户报障的那次卡死）。
            # 判据只认时间窗（见 `_recover`）。
            return True
        if tab in TAB_OFF:
            # 跑到「召唤灵 / 外观」：先点回「道具」，这一轮一击都不发
            self._recover(tab)
            return False
        # 认不出（窗口找不到 / 画面被挡）：不改、不停，按原节奏照点
        if not self._blind_logged:
            self._blind_logged = True
            log("macro guard: 认不出当前页签，按原节奏照点")
        return True

    def run(self) -> None:
        total = len(self._schedule)
        done = 0
        aborted = False
        self.failures = 0
        if not total:
            # 空调度表 + loop 会变成忙等，必须挡住
            self.finished_play.emit(True, 0)
            return
        # 起播缓冲：界面线程在 start() 前刚把主窗口最小化，窗口管理器和前台
        # 切换是异步的。不等这一下，第一击很可能还落在本程序窗口上
        # （或因为前台没切走而被自己吃掉）。
        if self._warmup_ms and not self._stop:
            time.sleep(self._warmup_ms / 1000.0)
        rn = self._round_clicks
        reported_total = 0 if self.loop else total
        while True:
            round_start = time.monotonic()
            for i, (gap, button, x, y) in enumerate(self._schedule):
                if self._stop:
                    aborted = True
                    break
                if gap > 0:
                    time.sleep(gap / 1000.0)
                if self._stop:
                    aborted = True
                    break
                if not self._gate(i, rn):
                    if self._stop:
                        aborted = True
                        break
                    done += 1
                    if done % 5 == 0:
                        self.progress.emit(done, reported_total)
                    continue
                try:
                    if not send_click(button, x, y):
                        self.failures += 1
                except Exception as e:  # noqa: BLE001
                    self.failures += 1
                    log("macro send_click 异常: %s" % e)
                done += 1
                if done % 5 == 0 or (not self.loop and done == total):
                    self.progress.emit(done, reported_total)
            if aborted or not self.loop:
                break
            if self._stop:
                aborted = True
                break
            # 单点击宏的一轮耗时可能接近 0，无限循环时会变成狂点（CPU 和游戏
            # 都受不了）。与相邻点击同样的保底间隔。
            elapsed_ms = (time.monotonic() - round_start) * 1000.0
            if elapsed_ms < MIN_GAP_MS:
                time.sleep((MIN_GAP_MS - elapsed_ms) / 1000.0)
            self.progress.emit(done, reported_total)
        self.finished_play.emit(not aborted, self.failures)


# --------------------------------------------------------------------- 热键
def to_pynput_hotkey(combo: str) -> str:
    """'ctrl+r' / 'f10' → pynput GlobalHotKeys 键名 '<ctrl>+r' / '<f10>'。"""
    from hotkey import to_pynput_combo

    parts = [p.strip() for p in combo.split("+") if p.strip()]
    fixed = []
    for p in parts:
        # f10 等功能键需要尖括号包裹
        if len(p) > 1 and p[0] in "fF" and p[1:].isdigit():
            fixed.append(f"<{p.lower()}>")
        else:
            fixed.append(p)
    return to_pynput_combo("+".join(fixed))


class _MacroHotkeyFilter(QObject, QAbstractNativeEventFilter):
    """截获发往本进程的 WM_HOTKEY，按注册 ID 分发到对应组合键。"""

    def __init__(self, svc: "MacroHotkeys"):
        QObject.__init__(self)
        QAbstractNativeEventFilter.__init__(self)
        self._svc = svc

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        try:
            et = bytes(eventType) if eventType is not None else b""
            if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                addr = int(message)
                if addr:
                    msg = ctypes.cast(addr, ctypes.POINTER(_MSG_STRUCT)).contents
                    if msg.message == WM_HOTKEY_MSG:
                        for combo, hid in self._svc._ids.items():
                            if hid == msg.wParam:
                                self._svc._fire(combo)
                                return True
        except Exception:  # noqa: BLE001
            pass
        return False


class _HotkeyBridge(QObject):
    """把热键触发从「钩子线程 / 窗口消息处理」排队到 GUI 线程再执行。

    2026-10-30 修「按很多遍 F9 才有反应」：以前钩子回调里直接跑整段业务
    （最小化窗口、查前台进程、发托盘气泡、建 QThread），钩子被拖住几十到
    几百毫秒，期间的 keyup 会丢；pynput 的 HotKey 只要丢了 keyup 就把该键
    永久留在「已按下」集合里，之后按多少次都不再触发。现在回调里只剩一次
    emit，业务全部由本对象在 GUI 线程执行。
    """

    def __init__(self, svc: "MacroHotkeys"):
        super().__init__()
        self._svc = svc

    @Slot(int)
    def on_vk(self, vk: int) -> None:
        """键盘钩子线程 → GUI 线程（Qt 自动按接收者线程排队）。"""
        combo = self._svc._vk_map.get(int(vk))
        if combo:
            self._svc._deliver(combo, from_hook=True)

    @Slot(str)
    def on_combo(self, combo: str) -> None:
        self._svc._deliver(combo, from_hook=False)


class MacroHotkeys:
    """按键模拟的全局热键。

    注册分三条路径，越靠前越可靠：

    1. **带修饰键**（`ctrl+r`）→ win32 `RegisterHotKey`（拦截式，键不会被
       游戏收到，所以只给组合键用）；
    2. **裸键**（`f9` / `f10`）→ `keyhook.KeyHook` 低级键盘钩子，不吞键；
    3. 以上都失败 → pynput 兜底。

    三条路径的触发**一律**经 `_HotkeyBridge` 排队到 GUI 线程再执行业务。
    """

    def __init__(self):
        self._app = None
        self._host = None
        self._ids: Dict[str, int] = {}
        self._callbacks: Dict[str, Callable[[], None]] = {}
        self._filter = None
        self._pynput = None
        self._hook = None
        self._vk_map: Dict[int, str] = {}
        self._bridge: Optional[_HotkeyBridge] = None
        self._next_id = 0xB281
        self._last_fire: Dict[str, float] = {}   # WM_HOTKEY 双通道上报去抖
        # 「哪条通道刚触发过」：跨通道去重用（见 _deliver），键为组合键
        self._last_src: Dict[str, Tuple[float, bool]] = {}

    def start(self, mapping: Dict[str, Callable[[], None]],
              app=None, host=None,
              backup: Optional[Sequence[str]] = None) -> Dict[str, str]:
        """注册全部热键，返回 {组合键: win32/keyhook/pynput/failed}。

        `backup`：需要在**主通道之外再挂一条 win32 通道**的组合键（2026-11-10，
        docs/需求-失控兜底.md §4）。动机是「停止键必须永远按得动」：低级键盘
        钩子会被 Windows 静默摘掉（实测 2026-11-10 那次丢了 9 小时的 F11），
        而 `RegisterHotKey` 是系统级注册、不会被摘。代价是**会吞键**——
        所以只给明确声明的键用（默认只有停止键），F9/F10 仍走裸键不吞键。
        """
        self.stop()
        if app is not None:
            self._app = app
        if host is not None:
            self._host = host
        self._callbacks = dict(mapping)
        if self._bridge is None:
            self._bridge = _HotkeyBridge(self)

        methods: Dict[str, str] = {}
        rest: List[str] = []
        bare: List[Tuple[str, int]] = []
        from hotkey import bare_vk, win_combo

        for combo in mapping:
            parsed = win_combo(combo)
            if parsed and self._host is not None and self._reg_win32(combo, parsed):
                methods[combo] = "win32"
                continue
            vk = bare_vk(combo)
            if vk is not None:
                bare.append((combo, vk))
            else:
                rest.append(combo)

        if bare:
            try:
                from keyhook import KeyHook

                self._hook = KeyHook()
                # KeyHook 在钩子线程 emit，本对象的槽在 GUI 线程 → 自动排队
                self._hook.fired.connect(self._bridge.on_vk)
                if self._hook.start([vk for _c, vk in bare]):
                    self._vk_map = {vk: c for c, vk in bare}
                    for c, _vk_ in bare:
                        methods[c] = "keyhook"
                else:
                    rest.extend(c for c, _ in bare)
                    self._hook = None
            except Exception as e:  # noqa: BLE001
                log("macro hotkeys keyhook 注册失败: %s" % e)
                rest.extend(c for c, _ in bare)
                self._hook = None

        if rest:
            try:
                from pynput import keyboard

                hotkeys = {}
                for c in rest:
                    hotkeys[to_pynput_hotkey(c)] = (
                        lambda cc: lambda: self._bridge.on_combo(cc))(c)
                self._pynput = keyboard.GlobalHotKeys(hotkeys)
                self._pynput.daemon = True
                self._pynput.start()
                for c in rest:
                    methods[c] = "pynput"
            except Exception as e:  # noqa: BLE001
                log("macro hotkeys pynput 注册失败: %s" % e)
                for c in rest:
                    methods[c] = "failed"

        # 备用通道（§4）：给声明的裸键再挂一条 win32 通道。必须放在 keyhook
        # 之后——只有确认主通道是 keyhook 的键才需要备用；已经走 win32 的键
        # 重复注册会自己撞自己（1409 键被占用）。
        for combo in (backup or ()):
            c = (combo or "").strip().lower()
            if not c or methods.get(c) != "keyhook":
                continue
            vk = bare_vk(c)
            if vk is None:
                continue
            if self._reg_win32(c, (0, vk)):
                log("hotkey backup %s -> win32（双通道：keyhook + 注册热键）" % c)
            else:
                log("hotkey backup %s 注册失败（被其他程序占用 / 窗口句柄不可用），"
                    "只剩键盘钩子" % c)
        return methods

    def _fire(self, combo: str) -> None:
        """WM_HOTKEY 入口（nativeEventFilter 在 GUI 线程调用它）。

        只做去抖 + 排队，真正的业务由 `_deliver` 在事件循环里执行——这样
        原生事件过滤器能立刻返回 False/True，不拖住 Qt 的消息处理。
        """
        combo = (combo or "").strip().lower()
        # Qt 会同时以 generic / dispatcher 两种类型上报同一条 WM_HOTKEY，需去抖
        now = time.monotonic()
        if now - self._last_fire.get(combo, 0.0) < 0.25:
            return
        self._last_fire[combo] = now
        self._deliver(combo, from_hook=False)

    def _deliver(self, combo: str, from_hook: bool) -> None:
        """GUI 线程执行真正的动作。

        `from_hook` 的按键已由 KeyHook 按「按下/抬起」去重，这里不再去抖；
        win32 路径的去抖在 `_fire` 里（同一条消息会被上报两次）。

        2026-11-10 加**跨通道去重**：同一个键同时挂了 win32 与 keyhook 两条
        通道（停止键，见 `start(backup=...)`）时，一次物理按下可能两条都触发，
        那就会「按一下停两次」。判据：同 combo、**来自不同通道**、
        间隔 < 250ms 的第二条丢弃。同一通道的连续触发不受影响（要靠它连按）。
        """
        combo = (combo or "").strip().lower()
        cb = self._callbacks.get(combo)
        if cb is None:
            return
        now = time.monotonic()
        prev = self._last_src.get(combo)
        if (prev is not None and prev[1] != from_hook
                and (now - prev[0]) < 0.25):
            return
        self._last_src[combo] = (now, from_hook)
        try:
            cb()
        except Exception as e:  # noqa: BLE001
            log("macro hotkey 回调异常: %s" % e)

    def _reg_win32(self, combo: str, parsed) -> bool:
        mods, vk = parsed
        self._next_id += 1
        try:
            ok = bool(ctypes.windll.user32.RegisterHotKey(
                ctypes.c_void_p(int(self._host.winId())), self._next_id, mods, vk))
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            self._ids[combo] = self._next_id
            self._ensure_filter()
        return ok

    def _ensure_filter(self) -> None:
        if self._filter is not None or self._app is None:
            return
        self._filter = _MacroHotkeyFilter(self)
        self._app.installNativeEventFilter(self._filter)

    def stop(self) -> None:
        user32 = ctypes.windll.user32
        for combo, hid in list(self._ids.items()):
            try:
                hwnd = ctypes.c_void_p(int(self._host.winId())) if self._host else None
                user32.UnregisterHotKey(hwnd, hid)
            except Exception:  # noqa: BLE001
                pass
        self._ids.clear()
        if self._filter is not None and self._app is not None:
            try:
                self._app.removeNativeEventFilter(self._filter)
            except Exception:  # noqa: BLE001
                pass
            self._filter = None
        if self._hook is not None:
            try:
                self._hook.stop()
            except Exception:  # noqa: BLE001
                pass
            self._hook = None
        self._vk_map.clear()
        self._last_fire.clear()
        self._last_src.clear()
        if self._pynput is not None:
            try:
                self._pynput.stop()
            except Exception:  # noqa: BLE001
                pass
            self._pynput = None
