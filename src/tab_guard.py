"""摆摊面板底栏「道具 / 召唤灵 / 外观」页签守卫。

需求见 `docs/需求-摆符页签守卫.md`（2026-12-09 用户报障后确认）。

**为什么要有这个模块**（用户 2026-12-09 原话：「点太快导致点到召唤灵页面就
取消摆符动作并且铃声提醒」）：

    摆临时符每一轮只有 2 击 —— ① 点右侧道具列表里的道具 ② 点上架弹窗的
    「上架」。用户 20 个宏的第 2 击落点实测 **rx 0.645~0.671 / ry 0.759~0.775**，
    而底栏「召唤灵」页签的中心是 **rx 0.660 / ry 0.790** —— **同一批像素**。

    上架弹窗盖在那条页签行上时，这一击是「上架」；弹窗还没画出来（游戏卡一下）、
    或已经被上一轮关掉时，同一击就变成「切页签」：面板切到召唤灵 → 游戏取消
    这次上架 → 这一格的摆符白点。更难受的是切过去以后还在继续点：第 1 击会点中
    召唤灵、第 2 击在它的上架弹窗里确认 → 把召唤灵按默认价摆上摊。

    单轮上限 120ms 压出来的实际节奏是 109ms（日志 23:22:06 实测），第 2 击只比
    第 1 击晚约 100ms 落下，已经贴着游戏画弹窗的耗时，所以「连续摆着突然切过去」。

本模块只做两件**纯几何 + 纯颜色**的事，不碰点击、不碰 Qt 事件循环：

  1. `TabWatcher.read()`：抓一小条底栏，按饱和度认出**现在选中的是哪个页签**；
  2. `point_of("道具")`：把「道具」页签的落点算出来（守卫回弹用）。

**几何来自用户 2026-12-09 的三张实拍**（客户区 1974×1167，`51830a16…png`）：
逐列量出三个按钮的边缘后在按钮内上方取纯填充色，得

    道具 (0.591, 0.790)   召唤灵 (0.660, 0.790)   外观 (0.724, 0.790)

**判据是饱和度**（选中的页签被点亮成橙金色，未选中的是淡米色）：
在上方纯填充处取一小块，HSV 的 S 实测 **选中 165~176 / 未选中 52~56**，
差三倍，阈值 110、并要求领先第二名 40 才算认得出 —— 认不出就返回空串，
调用方**什么都不做**（宁可不动，也不许点错）。

为什么不用 OCR：单次识别 10~20ms 且要等子进程回包，而这条判据要每轮都查；
抓一条 200×18 的小图 + 一次 `cv2.cvtColor` 实测 3~6ms，也不会因为模型没加载就失效。
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

import capture
from logger import log
from macro import client_rect_screen, find_target_window

# ---- 三个页签的中心（**历史 16:9 常量，仅作对照**；现行落点按画面比例取
# `lister_geom.tab_points`：16:9 基准 1920×1080 / 4:3 基准 1536×1152）--------
TAB_ITEM = (0.591, 0.790)      # 道具
TAB_PET = (0.660, 0.790)       # 召唤灵（摆符第 2 击的落点就压在它身上）
TAB_LOOK = (0.724, 0.790)      # 外观
TAB_NAMES: Tuple[str, ...] = ("道具", "召唤灵", "外观")
RATIOS: Dict[str, Tuple[float, float]] = {
    "道具": TAB_ITEM,
    "召唤灵": TAB_PET,
    "外观": TAB_LOOK,
}
# 只认这两个：外观不在摆符的点击路径上，少抓一块就少 2ms。
CHECKED: Tuple[str, ...] = ("道具", "召唤灵")

# ---- 取样块（相对页签中心；按钮内上方那段纯填充，避开文字）------------------
SWATCH_DY = -0.020        # 中心往上 2% 客户区高度（1136 基准下约 23px）
SWATCH_W = 0.016          # 取样宽（画面区宽度比例）
SWATCH_H = 0.016          # 取样高（客户区高度比例，约 18px）

# ---- 饱和度判据 ------------------------------------------------------------
SELECTED_MIN_S = 110.0    # 选中页签的填充饱和度下限（实测 165~176）
SELECTED_MARGIN = 40.0    # 还要领先第二名这么多才算认得出（实测差 110+）
UNKNOWN = ""              # 认不出（画面不对 / 页签行被挡住）


def _client(client) -> Optional[Tuple[int, int, int, int]]:
    try:
        x0, y0, x1, y1 = (int(v) for v in client)
    except (TypeError, ValueError):
        return None
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    return (x0, y0, x1, y1)


def _scene(client):
    """客户区 → `scene_geom.Scene`（16:9 / 4:3，带/不带标签栏、侧边面板都识别）。"""
    try:
        import scene_geom

        return scene_geom.detect_scene(client)
    except Exception as e:                       # noqa: BLE001
        log("tab guard scene detect failed: %s" % e)
        return None


def point_of(name: str, client) -> Optional[Tuple[int, int]]:
    """某个页签中心的屏幕物理像素坐标（16:9 / 4:3 各用自己标定的画面区坐标）。"""
    import lister_geom

    rect = _client(client)
    if rect is None:
        return None
    scene = _scene(rect)
    if scene is None:
        return None
    g = lister_geom.geom(scene.mode)
    base = g.tab_points.get(name) if g is not None else None
    if g is None or base is None:
        return None
    sx0, sy0, sx1, sy1 = scene.rect
    sw = float(sx1 - sx0)
    sh = float(sy1 - sy0)
    if sw < 8 or sh < 16:
        return None
    x = int(round(sx0 + float(base[0]) / float(g.base_w) * sw))
    y = int(round(sy0 + float(base[1]) / float(g.base_h) * sh))
    return (x, y)


def swatch_of(name: str, client) -> Optional[Tuple[int, int, int, int]]:
    """某个页签的「纯填充」取样矩形（物理像素，左上右下）。"""
    import lister_geom

    rect = _client(client)
    pt = point_of(name, client)
    scene = _scene(rect) if rect is not None else None
    if rect is None or pt is None or scene is None:
        return None
    g = lister_geom.geom(scene.mode)
    if g is None:
        return None
    sw = float(scene.rect[2] - scene.rect[0])
    sh = float(scene.rect[3] - scene.rect[1])
    dy, bw, bh = g.tab_swatch
    w = max(10, int(round(bw / float(g.base_w) * sw)))
    h = max(12, int(round(bh / float(g.base_h) * sh)))
    cy = pt[1] + int(round(dy / float(g.base_h) * sh))
    x0 = pt[0] - w // 2
    y0 = cy - h // 2
    return (x0, y0, x0 + w, y0 + h)


def band_rect(client, names=CHECKED) -> Optional[Tuple[int, int, int, int]]:
    """把要查的几个取样块并成**一条**矩形（一次抓图查多个页签，省一半时间）。"""
    boxes = [b for b in (swatch_of(n, client) for n in names) if b]
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def saturation(frame) -> float:
    """一小块 BGR 图的填充饱和度（HSV 的 S 中位数）。空图返回 0。"""
    if frame is None or getattr(frame, "size", 0) == 0:
        return 0.0
    try:
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    except Exception:                            # noqa: BLE001
        return 0.0
    if hsv.ndim != 3 or hsv.shape[2] < 2:
        return 0.0
    return float(np.median(hsv[:, :, 1]))


def pick_selected(sats: Dict[str, float]) -> str:
    """{页签名: 饱和度} → 选中的那个页签名；认不出返回空串。

    「认不出」比「猜一个」值钱：猜错会让守卫去点「道具」，而那时用户可能
    正停在上架弹窗上（点页签会把弹窗关掉，白丢一轮）。
    """
    items = sorted(((k, float(v)) for k, v in (sats or {}).items()),
                   key=lambda kv: kv[1], reverse=True)
    if not items:
        return UNKNOWN
    best, top = items[0]
    second = items[1][1] if len(items) > 1 else 0.0
    if top < SELECTED_MIN_S:
        return UNKNOWN
    if top - second < SELECTED_MARGIN:
        return UNKNOWN
    return best


def recover_point(client) -> Optional[Tuple[int, int]]:
    """「道具」页签的落点（守卫发现跑偏以后点回它）。"""
    return point_of("道具", client)


class TabWatcher:
    """抓底栏那条小图 → 认出当前选中的页签。

    与 `stall_watch.StallWatcher` 同一套坐标口径：宏里录下的窗口指纹
    （`macro["target"]`）→ `find_target_window` → `client_rect_screen` →
    比例还原 → `capture.grab_physical_rect`（**主线程调用**，grabWindow 非线程安全）。
    """

    def __init__(self, target: Optional[Dict[str, Any]] = None) -> None:
        self._target: Optional[Dict[str, Any]] = None
        self._hwnd: Optional[int] = None
        self._dpr = 1.0
        self.last = UNKNOWN
        self.ms = 0.0
        self.sats: Dict[str, float] = {}
        self.set_target(target)

    def set_target(self, target: Optional[Dict[str, Any]]) -> None:
        self._target = dict(target) if target else None
        self._hwnd = None
        self._dpr = 1.0
        self.last = UNKNOWN
        self.sats = {}

    @property
    def has_target(self) -> bool:
        return bool(self._target)

    def _resolve(self):
        """→ (hwnd, client_rect)；取不到返回 (None, None)。"""
        if not self._target:
            return None, None
        if self._hwnd is None:
            found = None
            try:
                found = find_target_window(self._target)
            except Exception as e:               # noqa: BLE001
                log("tab guard find window failed: %s" % e)
            hwnd = int(found["hwnd"]) if found and found.get("hwnd") else 0
            if not hwnd:
                # 2026-12-21：指纹没对上（换客户端 / 换窗口类，如 4:3 的 mygame_x64r）
                # → 退一步自动认游戏窗口（与识别高亮 / 前台守卫同一套）。
                try:
                    import charm_auto

                    fp = charm_auto.auto_game_target()
                    if fp:
                        found = find_target_window(fp)
                        hwnd = int(found["hwnd"]) if found and found.get("hwnd") else 0
                except Exception as e:           # noqa: BLE001
                    log("tab guard auto target failed: %s" % e)
                    hwnd = 0
            if not hwnd:
                return None, None
            self._hwnd = hwnd
            try:
                self._dpr = float(capture.dpr_for_window(hwnd) or 1.0)
            except Exception:                    # noqa: BLE001
                self._dpr = 1.0
        try:
            rect = client_rect_screen(self._hwnd)
        except Exception as e:                   # noqa: BLE001
            log("tab guard client rect failed: %s" % e)
            rect = None
        if not rect:
            self._hwnd = None
            return None, None
        return self._hwnd, rect

    def client_rect(self):
        _hwnd, rect = self._resolve()
        return rect

    def read(self) -> str:
        """→ "道具" / "召唤灵" / ""（认不出）。结果同时记在 `self.last` / `self.sats`。"""
        t0 = time.perf_counter()
        self.last = UNKNOWN
        self.sats = {}
        hwnd, rect = self._resolve()
        if not hwnd or not rect:
            self.ms = (time.perf_counter() - t0) * 1000.0
            return self.last
        band = band_rect(rect)
        if not band:
            self.ms = (time.perf_counter() - t0) * 1000.0
            return self.last
        try:
            # 先走窗口捕捉（PrintWindow，被遮挡也不受影响），失败退回截屏。
            rel = (band[0] - rect[0], band[1] - rect[1],
                   band[2] - rect[0], band[3] - rect[1])
            frame = capture.grab_window_rect(hwnd, rel, band, self._dpr)
        except Exception as e:                   # noqa: BLE001
            log("tab guard grab failed: %s" % e)
            frame = None
        if frame is None or getattr(frame, "size", 0) == 0:
            self.ms = (time.perf_counter() - t0) * 1000.0
            return self.last
        for name in CHECKED:
            box = swatch_of(name, rect)
            if not box:
                continue
            # 同一次抓图里切出该页签那一小块
            x0 = max(0, box[0] - band[0])
            y0 = max(0, box[1] - band[1])
            x1 = min(frame.shape[1], box[2] - band[0])
            y1 = min(frame.shape[0], box[3] - band[1])
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            self.sats[name] = saturation(frame[y0:y1, x0:x1])
        self.last = pick_selected(self.sats)
        self.ms = (time.perf_counter() - t0) * 1000.0
        return self.last
