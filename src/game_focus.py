"""全工具统一的「把游戏窗口放到最前台」能力（2026-12-14 用户要求提升为全局）。

背景
----
`macro.send_click` 是往**当前前台窗口**注入的：前台不是游戏，点击就落进别的
窗口。2026-12-13 摆临时符先爆出这问题（用户原话：「打开很多窗口的时候，点了
摆符里面的格子，工具并没有把游戏调用到前台，上上次就点到了其他窗口里面」），
当时只在摆符那一页修了；2026-12-14 用户复查发现「全自动抢非珍」照样有旧 bug
——起播只是「最小化本程序」，从没核实过前台到底是不是游戏。

三层结构
--------
1. `resolve_hwnd()`：找窗口。页面/宏里记的指纹（exe + 窗口类 + 标题 + 尺寸）
   对不上就退到 `charm_auto.auto_game_target()`——与「识别高亮」同一套认法，
   **能捕捉就能置前**；两路都没有才算真没有游戏窗口。
2. `force()`：强切。最小化先还原，`AttachThreadInput` 挂前台线程 + 
   `BringWindowToTop` + `SetForegroundWindow`（`macro.bring_to_front`）；不行
   再退 `SwitchToThisWindow`。**每次都要核实** `GetForegroundWindow == hwnd`，
   最多 `FOCUS_TRIES` 次。核实不过就返回失败——调用方必须放弃这一趟，绝不在
   不确定的前台发点击。
3. `FocusGuard` + `arm()/disarm()`：注入闸门，装在 `macro.send_click` 上。
   每一击发出前问一次「前台是不是游戏」：是 → 放行（一次 GetForegroundWindow，
   约 1 微秒，抢货节拍无感）；不是 → 先按节流强制切回（默认 0.25 秒最多一次），
   切不回来这一击就不发。

为什么闸门装在 `send_click` 而不是每个页面的调用点
--------------------------------------------------
全工具 40+ 处注入（日常页一个文件就 30 处），逐个加判断必漏；收口在唯一的
注入函数上，任何页面——包括以后新加的——都自动受保护。

失败开放的边界
--------------
闸门「从来没拿到过窗口句柄」时放行（保持老路径）：那种情况页面在开工前已经
自己报过「没找到游戏窗口」。但**一旦拿到过句柄又丢了**（游戏关掉 / 收进托盘），
之后一律拦下来——这正是「点进别的窗口」最危险的形态。
"""
from __future__ import annotations

import ctypes
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

import macro
from logger import log


# 强切最多试几次、两次之间等多久（120ms 是实测够让窗口管理器把前台交接完的值）
FOCUS_TRIES = 3
FOCUS_SETTLE_S = 0.12
# 闸门里两次强切之间的最小间隔：前台被抢时不要每一击都去抢一遍（会闪、也拖慢节拍）
FORCE_MIN_GAP_S = 0.25
# 「自动认游戏窗口」的指纹缓存时长：list_windows 要枚举所有顶层窗口，别每击都跑
AUTO_TARGET_TTL_S = 2.0


@dataclass
class FocusResult:
    """一次置前尝试的结果。`how` 只用于日志：already / forced / switch / by-target / none / failed。"""

    ok: bool = False
    why: str = ""
    hwnd: int = 0
    how: str = ""

    def __bool__(self) -> bool:               # 允许 `if force(...):`
        return bool(self.ok)


_auto_cache: Dict[str, Any] = {"fp": None, "ts": 0.0}


def _auto_target() -> Optional[Dict[str, Any]]:
    """自动认游戏窗口的指纹（带 2 秒缓存）。认不出来返回 None。"""
    now = time.monotonic()
    fp = _auto_cache.get("fp")
    ts = float(_auto_cache.get("ts") or 0.0)
    if fp and now - ts < AUTO_TARGET_TTL_S:
        return fp
    try:
        import charm_auto                       # 延迟导入：它带 cv2，别拖慢启动
        fp = charm_auto.auto_game_target()
    except Exception as e:                      # noqa: BLE001
        log("focus auto target failed: %s" % e)
        fp = None
    _auto_cache["fp"] = fp
    _auto_cache["ts"] = now
    return fp


def resolve_hwnd(target: Optional[Dict[str, Any]] = None,
                 *, allow_auto: bool = True) -> int:
    """按指纹找游戏窗口；指纹对不上就自动认（与识别高亮同一套）。找不到返回 0。"""
    hwnd = 0
    tgt = dict(target or {})
    if tgt:
        try:
            found = macro.find_target_window(tgt)
            hwnd = int((found or {}).get("hwnd") or 0)
        except Exception as e:                  # noqa: BLE001
            log("focus find target window failed: %s" % e)
    if not hwnd and allow_auto:
        fp = _auto_target()
        if fp:
            try:
                found = macro.find_target_window(fp)
                hwnd = int((found or {}).get("hwnd") or 0)
                if hwnd:
                    log("focus: 指纹没对上，改用自动认的游戏窗口 hwnd=%s" % hwnd)
            except Exception as e:              # noqa: BLE001
                log("focus auto find window failed: %s" % e)
    return hwnd


def _switch_to(hwnd: int) -> bool:
    """第二招：`SwitchToThisWindow`。前台锁把 SetForegroundWindow 拦掉时它常能过。

    只切焦点，不注入任何鼠标/键盘事件（AGENTS.md 红线不变）。
    """
    try:
        return bool(ctypes.windll.user32.SwitchToThisWindow(
            ctypes.c_void_p(int(hwnd)), True))
    except Exception:                           # noqa: BLE001
        return False


def force(target: Optional[Dict[str, Any]] = None, *,
          tries: int = FOCUS_TRIES,
          settle_s: float = FOCUS_SETTLE_S) -> FocusResult:
    """把游戏窗口放到最前台并**核实**。返回结果对象（可直接当 bool 用）。"""
    hwnd = resolve_hwnd(target)
    if not hwnd:
        # 拿不到句柄：退回按指纹置前的老路径（无法核实，`how` 里写明）
        try:
            ok = bool(macro.bring_target_to_front(dict(target or {})))
        except Exception as e:                  # noqa: BLE001
            log("focus bring_target_to_front failed: %s" % e)
            ok = False
        if ok:
            log("focus: 只能按指纹置前（拿不到 hwnd，无法核实）")
            return FocusResult(True, "", 0, "by-target")
        return FocusResult(
            False, "没找到游戏窗口（游戏没开 / 只剩托盘？）——这一趟不点", 0, "none")
    if macro.is_foreground(hwnd):
        return FocusResult(True, "", hwnd, "already")
    for attempt in range(max(1, int(tries))):
        try:
            if macro.bring_to_front(hwnd) and macro.is_foreground(hwnd):
                log("focus: 已置前 hwnd=%s（第 %d 次尝试）" % (hwnd, attempt + 1))
                return FocusResult(True, "", hwnd, "forced")
        except Exception as e:                  # noqa: BLE001
            log("focus bring_to_front failed: %s" % e)
        if _switch_to(hwnd) and macro.is_foreground(hwnd):
            log("focus: SwitchToThisWindow 生效 hwnd=%s" % hwnd)
            return FocusResult(True, "", hwnd, "switch")
        time.sleep(settle_s)
        # 窗口可能被重建 / 换了客户端，重找一次再试
        again = resolve_hwnd(target)
        if again:
            hwnd = again
    return FocusResult(
        False,
        "没能把游戏窗口切到前台（别的窗口一直抢焦点？）——这一趟不点，"
        "先把游戏点一下再重试",
        hwnd, "failed")


class FocusGuard:
    """注入闸门：每次注入前问一句「前台是游戏吗」。

    `armed` 之后才生效。前台是游戏 → 直接放行（一次 GetForegroundWindow）；
    不是 → 按节流强制切回，切不回来这一击不发（`skips` 计数）。

    线程安全：`ensure()` 会被播放线程调用，`arm()/disarm()` 在主线程；这里只
    对「上一次强切时刻」加锁，强切本身不加锁（Win32 调用本身是可重入的，
    真并发也只会多切一次，不会点错地方）。
    """

    def __init__(self, target: Optional[Dict[str, Any]] = None, *,
                 min_gap_s: float = FORCE_MIN_GAP_S, name: str = "") -> None:
        self._target: Dict[str, Any] = dict(target or {})
        self._hwnd = 0
        self._had_hwnd = False
        self._last_force = 0.0
        self._min_gap_s = max(0.0, float(min_gap_s))
        self._armed = False
        self._lock = threading.Lock()
        self._reason = ""
        self.name = name
        self.skips = 0          # 被拦下来的击数
        self.forces = 0         # 主动强切次数

    # ------------------------------------------------------------ 控制
    def set_target(self, target: Optional[Dict[str, Any]]) -> None:
        self._target = dict(target or {})
        self._hwnd = 0
        self._had_hwnd = False
        self._reason = ""

    def arm(self, target: Optional[Dict[str, Any]] = None) -> None:
        if target is not None:
            self.set_target(target)
        self._armed = True

    def disarm(self) -> None:
        self._armed = False
        self._hwnd = 0
        self._had_hwnd = False
        self._reason = ""

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def hwnd(self) -> int:
        return self._hwnd

    @property
    def reason(self) -> str:
        """最近一次拦截的原因（给状态栏用）。"""
        return self._reason

    # ------------------------------------------------------------ 判定
    def ensure(self) -> bool:
        """True = 允许注入（前台是游戏 / 未武装）；False = 这一击不许发。"""
        if not self._armed:
            return True
        hwnd = self._hwnd
        if not hwnd:
            hwnd = resolve_hwnd(self._target)
            if hwnd:
                self._hwnd = hwnd
                self._had_hwnd = True
            elif self._had_hwnd:
                # 曾经有窗口、现在找不到：游戏被关/被藏，绝不能盲点
                self.skips += 1
                self._reason = "游戏窗口不见了（关掉了 / 收进托盘？）"
                return False
            else:
                # 从来没有句柄：交给调用方的老路径（见模块注释「失败开放」）
                return True
        try:
            if macro.is_foreground(hwnd):
                self._reason = ""
                return True
        except Exception as e:                  # noqa: BLE001
            log("focus guard is_foreground failed: %s" % e)
        now = time.monotonic()
        with self._lock:
            if now - self._last_force < self._min_gap_s:
                self.skips += 1
                return False
            self._last_force = now
        self.forces += 1
        res = force(self._target)
        if res.ok:
            if res.hwnd:
                self._hwnd = res.hwnd
                self._had_hwnd = True
            self._reason = ""
            return True
        self.skips += 1
        self._reason = res.why
        if not res.hwnd:
            self._hwnd = 0
            self._had_hwnd = True                # 记住了：之后一律拦
        log("focus guard: 这一击不发——%s%s"
            % (res.why, ("（%s）" % self.name) if self.name else ""))
        return False


# 全工具共用一个闸门（同一时刻只会有一个功能在跑）
_GUARD = FocusGuard(name="tool")


def guard() -> FocusGuard:
    return _GUARD


def arm(target: Optional[Dict[str, Any]] = None) -> None:
    """武装注入闸门：之后每一击发出前都会核前台。"""
    _GUARD.arm(target)
    macro.set_foreground_gate(_GUARD.ensure)
    log("focus guard armed hwnd=%s" % (_GUARD.hwnd or "?"))


def disarm() -> None:
    """解除闸门（功能收尾时调用）。"""
    if _GUARD.armed:
        log("focus guard disarmed (skips=%d forces=%d)"
            % (_GUARD.skips, _GUARD.forces))
    _GUARD.disarm()
    macro.set_foreground_gate(None)


def focus_and_arm(target: Optional[Dict[str, Any]] = None) -> FocusResult:
    """置前 + 武装，一步到位：页面开工前用这个。

    置前失败**不武装**——那趟本来就不该发点击，别把闸门留成「armed 但没窗口」。
    """
    res = force(target)
    if res.ok:
        arm(target)
    return res


def ensure_foreground(hwnd: Optional[int] = None) -> bool:
    """轻量核查（不武装、不节流）：给「只想确认一下」的地方用。"""
    if hwnd:
        try:
            return bool(macro.is_foreground(int(hwnd)))
        except Exception:                       # noqa: BLE001
            return False
    return _GUARD.ensure()
