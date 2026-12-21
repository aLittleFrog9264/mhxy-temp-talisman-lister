"""游戏「画面区（内容区）」几何：识别 16:9 / 4:3 / 9:16 与标签栏高度。

背景（见原项目 `daily_home.detect_scene` 的实测口径）：
游戏客户端可以 16:9 / 4:3 / 竖屏 9:16 启动，并且可以**带多开标签栏**（标签页
启动）或**不带标签栏**（独立窗口 / 原生标题栏启动）：

  * 带标签栏：客户区高度 = 画面高度 + 标签栏高度（实测 39~57px）；
  * 不带标签栏：客户区就是画面区；
  * 画面区比例只可能是 16:9 / 4:3 / 9:16 之一，且锚定客户区左上；
  * 右侧停靠聊天面板会把客户区横向撑宽（宽高比大于画面比例）。

所以不能假定「整窗比例」也不能假定「标签栏恒占 4.93%」：先用三种比例反解
标签栏高度（取可行解里最小的），反解不出再退回「16:9 + 右侧多出来的是聊天
面板」的老口径。

摆符的坐标标定基准：**16:9 画面区 1920×1080**（原 1920×1136 含 56px 标签栏）
与 **4:3 画面区 1536×1152**（实拍 1536×1209 含 57px 标签栏；见 `lister_geom.py`）。
两种比例的「带标签栏 / 不带标签栏 / 带侧边聊天面板」都按同一份画面区坐标换算；
9:16 竖屏等其它比例**没有标定，一律拒绝摆符/录制/识别**。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

Rect = Tuple[int, int, int, int]

# 画面区基准（16:9）
BASE_W = 1920.0
BASE_H = 1080.0
# 标定原稿的客户区基准：1920×1136 = 1080 画面 + 56 标签栏
BASE_CLIENT_W = 1920.0
BASE_CLIENT_H = 1136.0
BASE_TAB_PX = 56.0

# 游戏支持的画面比例（竖屏 = 9:16）
SUPPORTED_ASPECTS: Tuple[Tuple[str, float], ...] = (
    ("16:9", 16.0 / 9.0),
    ("4:3", 4.0 / 3.0),
    ("9:16", 9.0 / 16.0),
)
# 标签栏高度上限：实测 39~57px，留到 72px
TAB_MAX_PX = 72.0
# 标签栏 / 画面区比例（仅用于「侧边聊天面板 + 反解失败」的兜底）
FALLBACK_TAB_RATIO = 56.0 / 1136.0


@dataclass(frozen=True)
class Scene:
    """去掉多开标签栏之后的画面区（屏幕物理像素）及其比例。"""

    rect: Rect
    mode: str            # "16:9" / "4:3" / "9:16"
    tab_px: int          # 顶部标签栏高度（0 = 不带标签栏）
    fallback: bool = False
    panel: bool = False  # 右侧停着聊天面板（客户区比画面宽）

    @property
    def unit(self) -> float:
        w = max(1.0, float(self.rect[2] - self.rect[0]))
        h = max(1.0, float(self.rect[3] - self.rect[1]))
        return min(w / BASE_W, h / BASE_H)

    @property
    def width(self) -> int:
        return int(self.rect[2] - self.rect[0])

    @property
    def height(self) -> int:
        return int(self.rect[3] - self.rect[1])


def _fallback_scene(client: Rect) -> Optional[Scene]:
    """反解不出三种比例 → 按 16:9 + 右侧聊天面板估算（沿用老口径）。"""
    x0, y0, x1, y1 = (int(v) for v in client)
    cw, ch = x1 - x0, y1 - y0
    if cw < 16 or ch < 16:
        return None
    tab = int(round(ch * FALLBACK_TAB_RATIO))
    sh = ch - tab
    if sh < 16:
        sh, tab = ch, 0
    sw = int(round(sh * SUPPORTED_ASPECTS[0][1]))
    if sw > cw:
        sw = cw
    panel = (cw - sw) > max(40, int(cw * 0.10))
    return Scene((x0, y0 + tab, x0 + sw, y1), "16:9", tab, True, panel)


def detect_scene(client: Optional[Rect]) -> Optional[Scene]:
    """客户区 → 画面区。三种支持比例反解标签栏高度，取可行解里最小的那个。

    - 16:9 带标签栏（1920×1136）→ tab=56；
    - 16:9 不带标签栏（1920×1080）→ tab=0；
    - 4:3 带/不带标签栏 → mode="4:3"（摆符已按 4:3 实拍单独标定，见 `lister_geom.py`）；
    - 右侧有聊天面板且不是三种比例 → fallback 估算（16:9 + 老比例标签栏）。
    """
    if not client:
        return None
    try:
        x0, y0, x1, y1 = (int(v) for v in client)
    except (TypeError, ValueError):
        return None
    w, h = x1 - x0, y1 - y0
    if w < 200 or h < 200:
        return None

    best: Optional[Tuple[str, float]] = None
    for name, ratio in SUPPORTED_ASPECTS:
        tab = h - w / ratio
        if -2.0 <= tab <= TAB_MAX_PX:
            if best is None or tab < best[1]:
                best = (name, tab)
    if best is None:
        return _fallback_scene((x0, y0, x1, y1))
    name, tab = best
    tab_i = max(0, int(round(tab)))
    return Scene((x0, y0 + tab_i, x1, y1), name, tab_i)


def supports_lister(scene: Optional[Scene]) -> bool:
    """摆符坐标在当前画面比例下是否已标定：16:9 与 4:3（均含带/不带标签栏）。

    9:16 竖屏与反解不出的比例仍未标定，调用方必须拒绝操作。
    """
    return bool(scene and scene.mode in ("16:9", "4:3"))


def baseline_to_content(
    box: Tuple[float, float, float, float],
    img_w: float = BASE_CLIENT_W,
    img_h: float = BASE_CLIENT_H,
) -> Tuple[float, float, float, float]:
    """把「原 1920×1136 客户区像素框」换算成画面区比例 (rx, ry, rw, rh)。

    原标定的客户区 = 1080 画面 + 56 标签栏：y 先减去基准标签栏再除以画面高度，
    x 仍按画面宽度。16:9 带标签栏时与旧口径逐像素等价；不带标签栏时也对得上。
    """
    x0, y0, x1, y1 = box
    w = float(img_w) or 1.0
    h = float(img_h) or BASE_CLIENT_H
    content_h = max(1.0, h - BASE_TAB_PX)
    return (
        x0 / w,
        (y0 - BASE_TAB_PX) / content_h,
        (x1 - x0) / w,
        (y1 - y0) / content_h,
    )
