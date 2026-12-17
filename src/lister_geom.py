"""摆符功能的「按画面比例」标定表（16:9 与 4:3）。

所有坐标都是**画面区基准像素**：x 从画面区左沿起、y 从画面区上沿起（已扣掉
多开标签栏）。运行时按 `scene_geom.detect_scene` 得到当前画面区 rect，再按
`基准坐标 ÷ 基准尺寸 × 当前画面区尺寸` 还原成屏幕像素——所以同一比例下窗口
缩放 / 带不带标签栏都自动适配。

标定来源
--------
* **16:9**（基准 1920×1080）：原「开心的工具箱」v1.19.7 的实拍口径
  （客户区 1920×1136 = 1080 画面 + 56 标签栏）：4×5 道具格、摊位计数两框、
  底栏三页签、预置 20 格宏的两击落点。
* **4:3**（基准 1536×1152）：用户 2026-12-17 提供的两张实拍
  （`1536×1209` = 1152 画面 + 57 标签栏，多开标签栏在客户区内）：
    - 摆摊「我的摊位 1/8 · 道具」页：4×5 道具格、摊位计数面板标题；
    - 点上道具后的「本服上架」弹窗：弹窗徽标、取消 / 本服上架按钮。
  实测：摊位计数两框 OCR 均读出 `我的摊位1/8`（置信 1.0）；底栏页签饱和度为
  选中 168 / 未选中 54（阈值 110、领先 40）；4×5 格中心与格框、上架按钮中心
  均以叠加图逐格核对。

注意：4:3 的界面布局**不是** 16:9 的等比缩放（格距 96→120、上架按钮在
右侧不同位置）。所以不能把 16:9 坐标直接套过来：每个比例各存一份；
跨比例回放标准两击宏时，按「格子名 → 当前比例格中心 → 当前比例上架按钮」
重新合成两次点击（见 `synth_slot_events`），而不是按比例缩放旧坐标。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

Point = Tuple[float, float]
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class ModeGeom:
    """某一画面比例下的全部摆符标定（画面区基准像素）。"""

    mode: str
    base_w: int
    base_h: int
    grid_box: Box                      # 4×5 道具格区域（等分 5 行 × 4 列）
    cell_cols: Tuple[int, ...]         # 4 列中心 x
    cell_rows: Tuple[int, ...]         # 5 行中心 y
    list_button: Point                 # 上架弹窗「本服上架 / 上架」按钮中心
    tab_points: Dict[str, Point]       # 底栏三页签中心
    tab_swatch: Tuple[float, float, float]   # 取样块 (dy, w, h)
    stall_panel: Box                   # 「我的摊位 N/M」面板标题行
    stall_dialog: Box                  # 上架弹窗左上角徽标「我的摊位 N/M」


_GEOMS: Dict[str, ModeGeom] = {
    "16:9": ModeGeom(
        mode="16:9",
        base_w=1920,
        base_h=1080,
        grid_box=(1072, 299, 1462, 785),       # 原 (1072,355)-(1462,841) − 标签栏 56
        cell_cols=(1123, 1219, 1315, 1411),
        cell_rows=(350, 446, 542, 638, 734),   # 原 406/502/598/694/790 − 56
        list_button=(1288, 817),
        tab_points={
            "道具": (1134.72, 841.44),
            "召唤灵": (1267.20, 841.44),
            "外观": (1390.08, 841.44),
        },
        tab_swatch=(-22.72, 30.72, 18.18),
        stall_panel=(450, 304, 640, 352),      # 原 (450,360)-(640,408) − 56
        stall_dialog=(496, 180, 700, 236),     # 原 (496,236)-(700,292) − 56
    ),
    "4:3": ModeGeom(
        mode="4:3",
        base_w=1536,
        base_h=1152,
        # 实拍 1536×1209（标签栏 57）：格框 (913,347)-(1393,947) → 画面区 y 减 57
        grid_box=(913, 290, 1393, 890),
        cell_cols=(973, 1093, 1213, 1333),     # 列距 120，格宽约 102
        cell_rows=(350, 470, 590, 710, 830),   # 实拍 407/527/647/767/887 − 57
        list_button=(1180, 925),               # 实拍「本服上架」中心 (1180,982) − 57
        tab_points={
            "道具": (987, 949),                # 实拍中心 y=1006 − 57
            "召唤灵": (1152, 949),
            "外观": (1317, 949),
        },
        tab_swatch=(-22, 24, 16),
        stall_panel=(130, 278, 330, 328),      # 实拍框 (130,335)-(330,385) − 57
        stall_dialog=(210, 121, 450, 191),     # 实拍框 (210,178)-(450,248) − 57
    ),
}


def geom(mode: str) -> Optional[ModeGeom]:
    return _GEOMS.get(str(mode or ""))


def modes() -> Tuple[str, ...]:
    return tuple(_GEOMS.keys())


def content_region(mode: str, attr: str) -> Optional[Dict[str, float]]:
    """标定项 → 画面区比例 `{rx, ry, rw, rh}`（给 `auto_region` 的 alt43 用）。"""
    g = _GEOMS.get(str(mode or ""))
    if g is None:
        return None
    attr = {"grid": "grid_box"}.get(str(attr or ""), str(attr or ""))
    box = getattr(g, attr, None)
    if not box or len(box) != 4:
        return None
    x0, y0, x1, y1 = box
    return {
        "rx": x0 / float(g.base_w),
        "ry": y0 / float(g.base_h),
        "rw": (x1 - x0) / float(g.base_w),
        "rh": (y1 - y0) / float(g.base_h),
    }


def slot_center(mode: str, row: int, col: int) -> Optional[Point]:
    """`行-列`（1 起）→ 画面区基准像素的中心点；越界返回 None。"""
    g = _GEOMS.get(str(mode or ""))
    if g is None:
        return None
    try:
        r, c = int(row), int(col)
    except (TypeError, ValueError):
        return None
    if not (1 <= r <= len(g.cell_rows) and 1 <= c <= len(g.cell_cols)):
        return None
    return (float(g.cell_cols[c - 1]), float(g.cell_rows[r - 1]))


def _to_screen(scene: Any, bx: float, by: float) -> Tuple[int, int]:
    g = _GEOMS.get(str(getattr(scene, "mode", "")))
    if g is None:
        return (int(round(bx)), int(round(by)))
    sx0, sy0, sx1, sy1 = scene.rect
    sw = float(max(1, sx1 - sx0))
    sh = float(max(1, sy1 - sy0))
    return (
        int(round(sx0 + bx / float(g.base_w) * sw)),
        int(round(sy0 + by / float(g.base_h) * sh)),
    )


def synth_slot_events(events: List[Dict[str, Any]], pos: Tuple[int, int],
                      scene: Any) -> List[Dict[str, Any]]:
    """跨比例回放：按格子名生成当前比例下的两次点击（保留原时间间隔）。

    `events` 是录制时的两条点击；`pos` 是 `parse_position` 给出的 (行, 列)；
    `scene` 是当前窗口检测出的 Scene。返回的新事件已带屏幕坐标 x/y，
    第 1 击 = 该格中心，第 2 击 = 当前比例的上架按钮中心。
    其余字段（button 等）沿用原事件；本函数不改原列表。
    """
    g = _GEOMS.get(str(getattr(scene, "mode", "")))
    if g is None:
        return [dict(e) for e in events or ()]
    center = slot_center(g.mode, pos[0], pos[1])
    if center is None:
        return [dict(e) for e in events or ()]
    p1 = _to_screen(scene, center[0], center[1])
    p2 = _to_screen(scene, g.list_button[0], g.list_button[1])
    out: List[Dict[str, Any]] = []
    targets = (p1, p2)
    t0 = int(events[0].get("t", 0)) if events else 0
    for i, ev in enumerate(list(events or ())[:2]):
        e = dict(ev)
        e["t"] = int(ev.get("t", t0))
        e["x"], e["y"] = targets[i]
        e["mode_synth"] = g.mode
        out.append(e)
    return out
