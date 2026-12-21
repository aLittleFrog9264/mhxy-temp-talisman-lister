"""摆临时符：认出右侧 4×5 道具格里「现在该摆哪一格」，交给页面点亮。

本模块只做**识别**，不往游戏里点击（2026-12-10 用户弃用自动点击方案：
「工具认出该点哪一格、在页面上点亮它，用户自己点」）。页面侧入口是
`macro_page.MacroPage._probe_target`：`CharmScanner` 抓窗口画面 → `scan_grid()`
打分 → `_set_hint_cell()` 点亮对应格子。

识别分三层：
  ① **颜色**：按蓝色掩膜逐格积分图数像素，回答「这一格能不能点」；
  ② **黑册否决**：跟「名字闸门否掉过的图标」像到 `ICON_VETO_NCC` 的直接不点；
  ③ **图标相似度**：静态参考图 `assets/charm_icon.png` + 运行期学到的正册，
     取最像的一张，≥`CHARM_NCC_MIN` 才算临时符；分数整体偏低时按
     `CHARM_PICK_MIN` / `CHARM_PICK_REL` 相对取线（见常量处的实测数据）。

为什么颜色不够：玄铁矛、绿宝石、玫瑰在 HSV 里同样落进蓝色那一段，纯颜色只能
回答「能不能点」，回答不了「是不是临时符」（2026-12-10 用户实跑踩过）。图标
相似度不是原尺寸模板匹配——格子统一缩到 40×40 再比，窗口大小 / dpr 变化都不
影响，实测 0.70~1.45 倍缩放下分数几乎不动。

`IconBook` 正册 / 黑册：以上架窗里的道具名为老师，放行过的图标记正册、否掉过的
记黑册（与第几格无关，道具前移照样有效），落盘 `charm_icons/`，下次启动直接
带着用。

坐标口径与项目其它页一致：客户区比例（`auto_region.box_to_ratio` / `from_ratio`，
x 按 16:9 画面区宽度、y 按客户区高度），窗口移动与等比缩放都不用重新标定。
基准图是用户 2026-12-10 给的两张 1920×1135 实拍。

历史：自动点击那一套（`AutoLister`）已于 2026-12-10 下线并删除；现行口径见
`docs/需求-摆符识别与高亮.md`。
"""
from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

import auto_region
import capture
import macro
import paths
from logger import log

# ---------------------------------------------------------------- 几何（1920×1136 基准）
#
# 2026-12-10 用用户两张实拍逐格量出来的（每格约 97×97，格子间隙靠内缩避开）：
#   列中心 x = 1123 / 1219 / 1315 / 1411（间距 96）
#   行中心 y =  406 /  502 /  598 /  694 /  790（间距 96）
#   外框取 (1072, 355) - (1462, 841)：每边多留 3~4px，容得下 ±2px 的取整误差。
GRID_COLS = 4
GRID_ROWS = 5
GRID_BOX = (1072, 355, 1462, 841)

# ---------------------------------------------------------------- 颜色判据
# 蓝色临时符的绶带 + 淡青纸面，两段色相都算上（实测每格 370~380 像素）：
BLUE_H_MIN = 70
BLUE_H_MAX = 135
BLUE_S_MIN = 60
BLUE_V_MIN = 60
# 一格里的蓝色像素占比下限：实测可上架的临时符格 6%~7%（560~660px / 97×97），
# 置灰格 0。取 3% 是两侧都留一倍余量；顺带把「相邻两格的道具蓝块被形态学连成
# 一片」这种跨格粘连挡在门外 —— 早先按连通域质心落格，粘连时会漏掉一格。
BLUE_CELL_MIN_RATIO = 0.03

# ---------------------------------------------------------------- 图标相似度（认「是不是临时符」）
#
# 2026-12-10 用户实跑报障：「把玄铁矛当成临时符上架了」。原因很直接——**颜色不够**：
# 玄铁矛（60 级武器）的图标也是青蓝色，绿宝石 / 绿藤 / 玫瑰在 HSV 里也都落进上面
# 那一段。纯颜色只能回答「这一格能不能点」，回答不了「这是不是临时符」。
#
# 所以再加一道：把格子里的图标抠出来缩成 40×40，跟一张**临时符缩略图**做归一化
# 互相关（`cv2.matchTemplate` + `TM_CCOEFF_NORMED`）。参考图是用户实拍里
# 4-1~4-4、5-1 五个真临时符格子取平均（`assets/charm_icon.png`），避开 JPEG 噪点。
#
# 2026-12-10 用用户那张混合背包的实拍标定（同一张图里既有临时符也有玄铁矛）：
#     临时符 0.89~0.97 ｜ 置灰的同款临时符 0.80~0.88（颜色闸门已经挡掉）
#     玄铁矛 0.15 ｜ 枪 0.02 ｜ 50 级绿藤 0.17 ｜ 反击/幸运/法术符 0.17~0.20
#     绿宝石 0.36 ｜ 玫瑰 -0.02 ｜ 白花 0.23 ｜ 红色 66 品 -0.13
#     整块格子在 0.70~1.45 倍缩放下重测：正样本最低 0.87、其它最高 0.37
# 0.60 这条线落在 0.37 与 0.87 中间，两边各留 0.23 的余量，比颜色判据稳得多。
CHARM_ICON_FILE = "charm_icon.png"
CHARM_ICON_SIZE = 40
# 一格里的图标取在哪：上下 5%~78%（避开下面那行「115级」），左右 8%~92%。
ICON_CROP = (0.05, 0.08, 0.78, 0.92)
# 4:3 专用抠图比例（2026-12-21 按用户 4:3 实拍标定）：4:3 格子里图标更靠上、
# 更大，沿用 16:9 的 5%~78% 会把「115级」那行也抠进去 —— 实测真临时符相似度
# 只有 0.15~0.19，反而被 1-2 的青蓝宝石（0.41）压过去（会点错成宝石）。
# 4:3 取 0%~62% 高、4%~90% 宽：同一张实拍 11 个真符 0.74~0.80，宝石/武器 ≤0.28。
ICON_CROP_43 = (0.00, 0.04, 0.62, 0.90)


def _icon_crop_for(mode: str) -> Tuple[float, float, float, float]:
    """按画面比例取图标抠图比例：4:3 用专用标定，其余（16:9）沿用老口径。"""
    return ICON_CROP_43 if str(mode or "") == "4:3" else ICON_CROP


CHARM_NCC_MIN = 0.60
# 「第一个该摆哪一格」的**相对**分数线（2026-12-10 实跑修正）：
# 背包里这批 115 级符跟参考图只像到 0.5x 左右，死守 CHARM_NCC_MIN(0.60) 会把真正
# 该摆的第一格排除掉，只剩偶然过线的一格 —— 表现就是「明明 2-4 是符，它点亮 4-1」。
#   CHARM_PICK_MIN：整盘最高分都低于它 → 这一帧当作没有临时符（不点亮，比亮错好）；
#   CHARM_PICK_REL：以最高分为基准往下取这么一段，且**上限仍是 CHARM_NCC_MIN**
#                   （最高分很高时维持原来的严格度，不会把玄铁矛/宝石放进来）。
CHARM_PICK_MIN = 0.50
CHARM_PICK_REL = 0.75


def load_icon_ref(path: Optional[str] = None):
    """读临时符缩略图。读不到返回 None（此时退回只按颜色认，行为同 v1.13.1）。"""
    target = path or str(paths.assets_dir() / CHARM_ICON_FILE)
    try:
        if not os.path.exists(target):
            log("charm auto icon ref missing: %s" % target)
            return None
        # 打包目录可能带中文（开心的工具箱），cv2.imread 在 Windows 上会读不到，
        # 统一走 fromfile + imdecode。
        buf = np.fromfile(target, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            log("charm auto icon ref decode failed: %s" % target)
            return None
        if img.shape[0] != CHARM_ICON_SIZE or img.shape[1] != CHARM_ICON_SIZE:
            img = cv2.resize(img, (CHARM_ICON_SIZE, CHARM_ICON_SIZE),
                             interpolation=cv2.INTER_AREA)
        return img
    except Exception as e:                        # noqa: BLE001
        log("charm auto icon ref failed: %s" % e)
        return None


ICON_REF = load_icon_ref()


def icon_patch(cell, mode: str = "16:9") -> Optional[np.ndarray]:
    """把一格图标抠成 `CHARM_ICON_SIZE × CHARM_ICON_SIZE`（BGR uint8）。

    `mode` 为 "4:3" 时用 4:3 实拍标定的抠图比例（`ICON_CROP_43`），其余沿用 16:9。
    """
    if cell is None or getattr(cell, "size", 0) == 0:
        return None
    h, w = cell.shape[:2]
    if h < 16 or w < 16:
        return None
    crop = _icon_crop_for(mode)
    y0, y1 = int(h * crop[0]), max(int(h * crop[2]), int(h * crop[0]) + 2)
    x0, x1 = int(w * crop[1]), max(int(w * crop[3]), int(w * crop[1]) + 2)
    try:
        return cv2.resize(cell[y0:y1, x0:x1], (CHARM_ICON_SIZE, CHARM_ICON_SIZE),
                          interpolation=cv2.INTER_AREA)
    except Exception as e:                        # noqa: BLE001
        log("charm auto icon patch failed: %s" % e)
        return None


def _best_ncc(patch, templates) -> float:
    """`patch` 与一堆模板里最像的那张的相似度（没有模板返回 -1）。"""
    best = -1.0
    if patch is None or not templates:
        return best
    for t in templates:
        if t is None or getattr(t, "shape", None) != patch.shape:
            continue
        try:
            v = float(cv2.matchTemplate(patch, t, cv2.TM_CCOEFF_NORMED)[0][0])
        except Exception:                         # noqa: BLE001
            continue
        if v > best:
            best = v
    return best


def icon_score(cell, ref=None, mode: str = "16:9") -> float:
    """一格图标与「临时符」参考图的相似度（-1~1，同图 1.0）。

    `mode` 同 `icon_patch`：4:3 格子按 4:3 专用抠图比例算。
    """
    r = ICON_REF if ref is None else ref
    if r is None:
        return 0.0
    patch = icon_patch(cell, mode)
    if patch is None:
        return 0.0
    try:
        return float(cv2.matchTemplate(patch, r, cv2.TM_CCOEFF_NORMED)[0][0])
    except Exception as e:                        # noqa: BLE001
        log("charm auto icon score failed: %s" % e)
        return 0.0


# ---------------------------------------------------------------- 图标记忆（运行期学习）
#
# 为什么要有它：静态参考图 `assets/charm_icon.png` 只是**一种**临时符的样子，
# 而背包里常混着好几种；法宝碎片、玄铁矛这类干扰项更是没有参考图。
# 2026-12-10 第四轮实跑日志里 71 次扫描全是「认成临时符 0 格」→ 这一层完全没
# 起作用，每轮都靠「认不出就退回蓝色格」把法宝碎片点开（名字闸门拦住了，没摆错，
# 但用户看得见，而且同一块会被反复点）。
#
# 记法很直白：**名字闸门就是老师**。
#   * 名字含「临时符」→ 这一格的图标进**正册**，下次直接认出来；
#   * 名字不是「临时符」→ 进**黑册**，以后不再点它（与它在第几格无关）。
# 正/黑册落盘到 `charm_icons/`，下次启动直接带着用，不必每次重新摸雷。
CHARM_ICON_MEM_DIR = "charm_icons"
# 黑册否决线：跟「被否掉的那张图」像到这个程度就不再点它。取 0.87 是因为同一件
# 道具在同一块屏幕上前后两帧的相似度通常 >0.95（只有 JPEG 噪点与一格位移的差），
# 而不同道具之间实测 <0.60；线放高一点，免得把另一种临时符误否决掉。
ICON_VETO_NCC = 0.87
# 正册去重线：像到这个程度算同一张，不重复存。
ICON_DUP_NCC = 0.90
# 正册 / 黑册各最多记几张（超了淘汰最早的）。
ICON_MEM_MAX = 16


def icon_mem_dir() -> Path:
    return paths.app_dir() / CHARM_ICON_MEM_DIR


class IconBook:
    """按「图标长相」记住哪些是临时符、哪些不是（可落盘复用）。"""

    def __init__(self, store: Optional[Path] = None) -> None:
        self._store = store
        self.pos: List[np.ndarray] = []
        self.neg: List[np.ndarray] = []

    # ---- 读
    def load(self) -> int:
        """从磁盘装载正/黑册，返回读到的张数。读不到就当空册。"""
        if self._store is None or not self._store.is_dir():
            return 0
        for kind, book in (("pos", self.pos), ("neg", self.neg)):
            try:
                files = sorted(self._store.glob("%s_*.png" % kind))[:ICON_MEM_MAX]
            except Exception as e:                # noqa: BLE001
                log("charm auto icon book glob failed: %s" % e)
                continue
            for f in files:
                try:
                    img = cv2.imdecode(np.fromfile(str(f), dtype=np.uint8),
                                       cv2.IMREAD_COLOR)
                except Exception:                 # noqa: BLE001
                    img = None
                if img is None:
                    continue
                if img.shape[:2] != (CHARM_ICON_SIZE, CHARM_ICON_SIZE):
                    img = cv2.resize(img, (CHARM_ICON_SIZE, CHARM_ICON_SIZE),
                                     interpolation=cv2.INTER_AREA)
                book.append(img)
        return len(self.pos) + len(self.neg)

    # ---- 写
    def add(self, patch, ok: bool) -> bool:
        """记一张图标。返回 True 表示是**新学到的**（已去重）。"""
        if patch is None or getattr(patch, "size", 0) == 0:
            return False
        book = self.pos if ok else self.neg
        if _best_ncc(patch, book) >= ICON_DUP_NCC:
            return False
        book.append(patch)
        if len(book) > ICON_MEM_MAX:
            book.pop(0)
        self._save(patch, ok)
        return True

    def _save(self, patch, ok: bool) -> None:
        if self._store is None:
            return
        try:
            self._store.mkdir(parents=True, exist_ok=True)
            tag = hashlib.md5(patch.tobytes()).hexdigest()[:12]
            path = self._store / ("%s_%s.png" % ("pos" if ok else "neg", tag))
            if path.exists():
                return
            okc, buf = cv2.imencode(".png", patch)
            if okc:
                path.write_bytes(buf.tobytes())
        except Exception as e:                    # noqa: BLE001
            log("charm auto icon book save failed: %s" % e)

    # ---- 判
    def score(self, patch) -> float:
        """与正册最像的那张的相似度（空册给 0）。"""
        return max(0.0, _best_ncc(patch, self.pos))

    def veto(self, patch) -> bool:
        """这张图标是不是「已经确认不是临时符」的那一类。"""
        return _best_ncc(patch, self.neg) >= ICON_VETO_NCC

# ---------------------------------------------------------------- 游戏窗口自动识别
# 与 `stall_ledger_page` 同一套口径：本机 exe = mytabctrl_x64r.exe、窗口类含 mytabctrl、
# 标题常是角色名，所以 exe / 窗口类 / 标题三路都认；多开时取客户区最大的那个。
GAME_EXES = {"mytabctrl_x64r.exe", "mytabctrl_x64.exe", "mytabctrl.exe"}
GAME_TITLE_KEYS = ("梦幻西游",)
MIN_CLIENT_W = 800
MIN_CLIENT_H = 600


def grid_region() -> Dict[str, Any]:
    """4 列 × 5 行道具格的区域副本（16:9 与 4:3 各自标定的画面区比例）。

    2026-12-21：4:3 支持 —— 4:3 不是 16:9 的等比缩放（格距 96→120、格框更宽），
    单独用 `lister_geom` 的 4:3 实拍标定（1536×1209 = 1152 画面 + 57 标签栏：
    格框 (913,347)-(1393,947)，换算到 1536×1152 画面区基准）。
    """
    import lister_geom

    return auto_region.box_to_ratio(
        GRID_BOX, alt43=lister_geom.content_region("4:3", "grid")
    )


# ---------------------------------------------------------------- 看图（纯函数，可测）
@dataclass
class GridScan:
    """一次「扫道具格」的结果。"""

    cell: Optional[Tuple[int, int]] = None    # 首选格（row, col），都从 0 数；None = 没认出来
    cells: int = 0                            # 可考虑的蓝色格数（已剔掉黑册）
    charm: int = 0                            # 图标相似度认成「临时符」的格数
    top: float = 0.0                          # 所有格子里最高的图标相似度（诊断用）
    vetoed: int = 0                           # 被黑册否决掉（已确认不是临时符）的格数
    candidates: List[Tuple[int, int]] = field(default_factory=list)   # 认成临时符的格
    blues: List[Tuple[int, int]] = field(default_factory=list)        # 只是蓝色的格
    scores: Dict[Tuple[int, int], float] = field(default_factory=dict)  # 每格的图标相似度
    ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.cell is not None

    def pick(self, skip=()) -> Optional[Tuple[int, int]]:
        """挑**第一个**该点的格子：行优先（最靠上、同行最靠左），不是分数最高。

        2026-12-10 用户实跑报障：「很明显识别错了」——工具点亮 5-4，可真正该摆的是
        4-4。根因就在这里：`candidates` 是按**相似度降序**排的（为了让诊断好看），
        直接取第 0 个就等于「挑最像的」，5-4 的图标比 4-4 干净、分数略高，于是
        越过了上面一行。用户要的是「右上角往下、从左往右的第一个」，**位置优先**。

        退回蓝色格是给「正册还没学到东西 / 换了皮肤导致相似度整体偏低」留的活路——
        那种情况下靠上架窗里的道具名闸门兜底（放行一次就把图标记进正册）。
        注意 `blues` 里已经剔除过黑册，所以已知的非临时符不会被退回。
        """
        for c in sorted(self.candidates):      # (row, col) 升序 = 行优先
            if c not in skip:
                return c
        if not self.candidates:
            for c in sorted(self.blues):
                if c not in skip:
                    return c
        return None


def _cell_box(w: int, h: int, row: int, col: int) -> Tuple[int, int, int, int]:
    """抓图里第 row 行第 col 列那一格的像素框。"""
    cw = float(w) / GRID_COLS
    ch = float(h) / GRID_ROWS
    return (
        int(col * cw),
        int(row * ch),
        int(min(w, (col + 1) * cw)),
        int(min(h, (row + 1) * ch)),
    )


_GLOBAL_REF = object()          # 哨兵：`scan_grid()` 不传 ref 时用模块级参考图


def charm_candidates(scores: Dict[Tuple[int, int], float]) -> List[Tuple[int, int]]:
    """按**相对分数线**挑出「可以当临时符」的格子，行优先排序（纯函数，可测）。

    为什么不用固定阈值（2026-12-10 两次实跑）：背包里这批 115 级符跟参考图只像到
    0.5x 左右，死守 `CHARM_NCC_MIN=0.60` 会把**真正该摆的第一格**排除掉 —— 用户看到
    的就是「明明 2-4 是符，它点亮 4-1」。规则：
      * 整盘最高分 < `CHARM_PICK_MIN` → 这一帧当作没有临时符（不点亮，比亮错好）；
      * 否则分数线 = `max(CHARM_PICK_MIN, 最高分 × CHARM_PICK_REL)`，**上限**
        `CHARM_NCC_MIN`（最高分很高时维持原来的严格度，不会把玄铁矛/宝石放进来）。
    """
    if not scores:
        return []
    top = max(scores.values())
    if top < CHARM_PICK_MIN:
        return []
    cut = min(CHARM_NCC_MIN, max(CHARM_PICK_MIN, top * CHARM_PICK_REL))
    return sorted(k for k, v in scores.items() if v >= cut)


def scan_grid(frame, ref=_GLOBAL_REF, book: Optional[IconBook] = None,
              mode: str = "16:9") -> GridScan:
    """在一帧「4×5 道具格」里挑出**第一个真·临时符**（`mode` = 当前画面比例）。

    三步走：
      ① **颜色**：找蓝色图标（蓝色临时符的绶带 + 淡青纸面）。这一步回答「能不能点」，
         但答不了「是不是临时符」—— 玄铁矛 / 法宝碎片 / 绿宝石同样会被认成蓝色；
      ② **黑册否决**：跟「名字闸门否掉过的图标」像到 `ICON_VETO_NCC` 的，直接不点；
      ③ **图标相似度**：静态参考图（`assets/charm_icon.png`）+ 运行期学到的正册，
         取最像的一张，≥`CHARM_NCC_MIN` 才算临时符。
    `ref=None` 时不启用第 ③ 步的静态参考图（纯颜色 + 黑册，单元测试用）。
    """
    out = GridScan()
    use_ref = ICON_REF if ref is _GLOBAL_REF else ref
    if frame is None or getattr(frame, "size", 0) == 0:
        return out
    t0 = time.perf_counter()
    try:
        h, w = frame.shape[:2]
        if w < 32 or h < 32:
            return out
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        mask = (
            (hue >= BLUE_H_MIN)
            & (hue <= BLUE_H_MAX)
            & (sat >= BLUE_S_MIN)
            & (val >= BLUE_V_MIN)
        ).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        # 逐格数蓝色像素（积分图，20 个格子各取一次和），不按连通域质心落格：
        # 两块蓝色粘在一起时质心只会落在其中一格，另一格就漏了。
        integ = cv2.integral(mask)
        cw = float(w) / GRID_COLS
        ch = float(h) / GRID_ROWS
        cell_min = max(28.0, BLUE_CELL_MIN_RATIO * cw * ch)
        blue = []
        for row in range(GRID_ROWS):
            for col in range(GRID_COLS):
                x0, y0, x1, y1 = _cell_box(w, h, row, col)
                total = (
                    integ[y1, x1] - integ[y0, x1] - integ[y1, x0] + integ[y0, x0]
                ) / 255.0
                if total >= cell_min:
                    blue.append((row, col))
        # 逐格算图标分数：先过黑册（已确认不是临时符的，直接不点），再比正册与
        # 静态参考图。分数高的排前面 —— 正册认出来的比「只是蓝」的优先。
        scored: List[Tuple[float, int, int]] = []
        for row, col in blue:
            x0, y0, x1, y1 = _cell_box(w, h, row, col)
            patch = icon_patch(frame[y0:y1, x0:x1], mode)
            if book is not None and patch is not None and book.veto(patch):
                out.vetoed += 1
                continue
            score = 0.0
            if use_ref is not None or book is not None:
                if use_ref is not None:
                    score = icon_score(frame[y0:y1, x0:x1], use_ref, mode)
                if book is not None and patch is not None:
                    score = max(score, book.score(patch))
            out.blues.append((row, col))
            out.scores[(row, col)] = float(score)
            scored.append((score, row, col))
        out.cells = len(out.blues)
        out.top = max([s for s, _r, _c in scored], default=0.0)
        if use_ref is not None or book is not None:
            # 候选的分数线**相对**取，不是死守 0.60：
            # 2026-12-10 实跑，背包里这批 115 级符跟参考图只像到 0.5x，一刀切 0.60
            # 会把**真正该摆的第一格**（2-4）整个排除，只剩偶然过线的一格（4-1），
            # 于是「明亮的地方它偏不选」。改成：
            #   * 整盘最高分都不到 `CHARM_PICK_MIN` → 认定这一帧没有临时符（宁可不亮）；
            #   * 否则以「最高分往下 `CHARM_PICK_REL`」为线，且不超过 `CHARM_NCC_MIN`
            #     —— 最高分很高时（0.9x）仍然是原来那么严，不会把干扰项放进来。
            out.candidates = charm_candidates(out.scores)
            out.charm = len(out.candidates)
        out.cell = out.pick()
    except Exception as e:                        # noqa: BLE001
        log("charm auto scan failed: %s" % e)
        out.cell = None
    out.ms = (time.perf_counter() - t0) * 1000.0
    return out


# ---------------------------------------------------------------- 窗口与抓图
def auto_game_target() -> Optional[Dict[str, Any]]:
    """自动认游戏窗口，返回指纹（exe + 窗口类 + 尺寸），找不到返回 None。"""
    try:
        wins = macro.list_windows()
    except Exception as e:                        # noqa: BLE001
        log("charm auto list windows failed: %s" % e)
        return None
    best_hwnd = 0
    best_area = 0
    for w in wins:
        hwnd = int(w.get("hwnd") or 0)
        if not hwnd:
            continue
        exe = str(w.get("exe") or "").lower()
        cls = str(w.get("cls") or "").lower()
        title = str(w.get("title") or "")
        if not (
            exe in GAME_EXES
            or "mytabctrl" in exe
            or "mytabctrl" in cls
            or any(k in title for k in GAME_TITLE_KEYS)
        ):
            continue
        try:
            client = macro.client_rect_screen(hwnd)
        except Exception:                         # noqa: BLE001
            client = None
        if not client:
            continue
        ww = int(client[2]) - int(client[0])
        hh = int(client[3]) - int(client[1])
        if ww < MIN_CLIENT_W or hh < MIN_CLIENT_H:
            continue                          # 同进程里 237×39 那种辅助窗不算
        if ww * hh > best_area:
            best_area, best_hwnd = ww * hh, hwnd
    if not best_hwnd:
        return None
    return macro.fingerprint_of(best_hwnd)


class CharmScanner:
    """抓「道具格 / 弹窗按钮 / 道具名」三块图。

    抓图必须主线程（`QScreen.grabWindow` 非线程安全），所以这里只被页面的
    定时器（主线程）调用，和 `stall_watch` / `tab_guard` 同一条规矩。
    """

    def __init__(self, target: Optional[Dict[str, Any]] = None) -> None:
        self._target: Optional[Dict[str, Any]] = None
        self._hwnd: Optional[int] = None
        self._dpr = 1.0
        # 最近一次抓图时当前游戏窗口的画面比例（"16:9" / "4:3"）；
        # `scan_grid(..., mode=scanner.mode)` 用它选 4:3 专用图标抠图比例。
        self.mode = "16:9"
        self.set_target(target)

    @property
    def target(self) -> Optional[Dict[str, Any]]:
        return dict(self._target) if self._target else None

    def set_target(self, target: Optional[Dict[str, Any]]) -> None:
        self._target = dict(target) if target else None
        self._hwnd = None
        self._dpr = 1.0
        self.mode = "16:9"

    def resolve(self) -> bool:
        """确定目标窗口（有指纹按指纹找，找不到就自动认游戏窗口）。"""
        if self._hwnd and self.client_rect() is not None:
            return True
        self._hwnd = None
        if self._target:
            try:
                found = macro.find_target_window(self._target)
            except Exception as e:                # noqa: BLE001
                log("charm auto find window failed: %s" % e)
                found = None
            if found and found.get("hwnd"):
                self._hwnd = int(found["hwnd"])
        if self._hwnd is None:
            fp = auto_game_target()
            if not fp or not fp.get("hwnd"):
                return False
            self._target = fp
            self._hwnd = int(fp["hwnd"])
        try:
            self._dpr = float(capture.dpr_for_window(self._hwnd) or 1.0)
        except Exception:                         # noqa: BLE001
            self._dpr = 1.0
        return True

    def client_rect(self) -> Optional[Tuple[int, int, int, int]]:
        if not self._hwnd:
            return None
        try:
            rect = macro.client_rect_screen(self._hwnd)
        except Exception as e:                    # noqa: BLE001
            log("charm auto client rect failed: %s" % e)
            return None
        if not rect:
            self._hwnd = None
        return rect

    def _grab(self, region: Dict[str, Any]):
        hwnd = self._hwnd
        rect = self.client_rect()
        if not hwnd or not rect:
            return None
        try:
            import scene_geom

            scene = scene_geom.detect_scene(rect)
            self.mode = scene.mode if scene is not None else ""
        except Exception:                         # noqa: BLE001
            self.mode = "16:9"
        abs_rect = auto_region.from_ratio(region, rect)
        if not abs_rect:
            return None
        try:
            # 先走「窗口捕捉」（PrintWindow）：游戏被挡住、不在前台也认得出；
            # 抓不到（比如跨权限被拦）再退回截屏。
            rel = (
                abs_rect[0] - rect[0],
                abs_rect[1] - rect[1],
                abs_rect[2] - rect[0],
                abs_rect[3] - rect[1],
            )
            return capture.grab_window_rect(hwnd, rel, abs_rect, self._dpr)
        except Exception as e:                    # noqa: BLE001
            log("charm auto grab failed: %s" % e)
            return None

    def grab_grid(self):
        return self._grab(grid_region())

