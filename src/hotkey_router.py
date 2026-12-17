"""按「当前激活的功能页」分发热键。

需求（2026-10-30 用户明确）：
  「我想把每个功能的热键独立区分，例如坐标预览里面的 Ctrl+W，如果软件点到
    按键模拟这个功能里面，那么这个热键其实是应该不能使用的」

为什么需要一层路由，而不是各页自己注册：
  * `Ctrl+R` 在「按键模拟」和「抢非珍品」两页都要用（开始/结束录制），
    各注册一次 `RegisterHotKey` 必然有一方失败（错误码 1409 键被占用），
    表现就是「在抢非珍品页按 Ctrl+R 没反应」；
  * 同一个组合键在不同页代表不同动作（`F10` 在按键模拟页=紧急停止回放，
    在抢非珍品页=购买请求），只有集中注册才能按页分流。

所以：组合键**只向系统注册一次**（去重），触发时查「当前页 → 回调」表；
当前页没绑定就忽略并写日志。
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional

from logger import log
from macro import MacroHotkeys


class HotkeyRouter:
    """组合键 → { 页面序号: 回调 }，按当前页分发。"""

    def __init__(self) -> None:
        self._routes: Dict[str, Dict[int, Callable[[], None]]] = {}
        self._combos: List[str] = []
        self._active = 0
        self._svc: Optional[MacroHotkeys] = None
        self.methods: Dict[str, str] = {}
        self.ignored = 0        # 因「不在本页」被忽略的次数（排查用）
        # 需要「备用通道」的组合键（2026-11-10，docs/需求-失控兜底.md §4）：
        # 这类键同时挂 keyhook 与 RegisterHotKey，防止钩子被系统静默摘掉后失效。
        self._backup: List[str] = []

    # ------------------------------------------------------------ 绑定
    def request_backup(self, combo: str) -> None:
        """声明「这个键必须永远按得动」：额外挂一条 win32 注册热键。

        页面在 `start_hotkeys` 里调用（必须早于 `start()`）。代价是该键会被
        `RegisterHotKey` 吞掉、游戏收不到——所以只有停止键配用。
        """
        combo = (combo or "").strip().lower()
        if combo and combo not in self._backup:
            self._backup.append(combo)

    def bind(self, page: int, combo: str, callback: Callable[[], None]) -> None:
        combo = (combo or "").strip().lower()
        if not combo:
            return
        page = int(page)
        page_map = self._routes.setdefault(combo, {})
        if page in page_map:
            log(
                "hotkey %s 在页面 %d 已绑定，改为覆盖（%r -> %r）"
                % (combo, page, page_map[page], callback)
            )
        page_map[page] = callback
        if combo not in self._combos:
            self._combos.append(combo)

    def combos(self) -> List[str]:
        return list(self._combos)

    # ------------------------------------------------------------ 当前页
    def set_active(self, page: int) -> None:
        page = int(page)
        if page != self._active:
            log("hotkey active page -> %d" % page)
        self._active = page

    def active(self) -> int:
        return self._active

    # ------------------------------------------------------------ 分发
    def dispatch(self, combo: str) -> None:
        combo = (combo or "").strip().lower()
        page_map = self._routes.get(combo) or {}
        cb = page_map.get(self._active)
        if cb is None:
            # 不在本页：不执行（这就是「热键独立区分」的落点）
            self.ignored += 1
            log(
                "hotkey %s ignored: 当前页 %d 未绑定（绑定页 %s）"
                % (combo, self._active, sorted(page_map))
            )
            return
        try:
            log("hotkey %s -> page %d" % (combo, self._active))
            cb()
        except Exception as e:  # noqa: BLE001
            log("hotkey %s 回调异常: %s" % (combo, e))

    # ------------------------------------------------------------ 生命周期
    def start(self, app=None, host=None) -> Dict[str, str]:
        """把去重后的全部组合键注册一次，返回 {组合键: win32/pynput/failed}。"""
        mapping: Dict[str, Callable[[], None]] = {}
        for c in self._combos:
            # 默认参数绑定，避免闭包共享最后一个 combo
            mapping[c] = lambda combo=c: self.dispatch(combo)
        self._svc = MacroHotkeys()
        self.methods = self._svc.start(
            mapping, app=app, host=host, backup=list(self._backup)
        )
        return self.methods

    def failed(self) -> List[str]:
        return [c for c, m in self.methods.items() if m == "failed"]

    def stop(self) -> None:
        if self._svc is not None:
            try:
                self._svc.stop()
            except Exception:  # noqa: BLE001
                pass
            self._svc = None
