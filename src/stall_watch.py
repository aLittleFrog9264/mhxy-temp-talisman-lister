"""摊位摆满检测：读「我的摊位 N/M」，判定摊位是否已经摆满。

需求见 `docs/需求-摊位摆满停止.md`（2026-11-10 与用户逐项确认）。

**两个页面状态、两处位置**（用户 2026-11-10 指出，实测确认）：

    ┌ 摆摊界面（还没点上架）      计数 = 面板标题行   (450,360)-(640,408)
    └ 上架弹窗打开               计数 = 弹窗左上徽标 (496,236)-(700,292)

只认一处会有一半时间读不到：点道具上架的时间占大部分，那时面板标题正被弹窗
盖住。两处都试、谁读得出用谁；靠锚点（必须同时含「摊」「位」）自动分辨，
交叉误判实测为 0——面板框套购买确认界面只读到「我的」，购买确认界面框套摆摊界面读成 'Th'。

为什么单独一个模块：
  * 判定规则（锚点 / 取数 / 比对）是**纯函数**，`tools/test_macro.py` 能直接覆盖，
    不用起界面、不用真屏；
  * 抓图要窗口与客户区矩形，和「按键模拟」页的回放逻辑无关，放页面里会把
    `macro_page.py` 再撑大一圈（那个文件已经 800 行）。

关键约束（与价格 OCR 同源，见 docs/需求-价格OCR.md）：
  * 位置**写死**成 `auto_region.STALL_COUNT_BOX` / `STALL_COUNT_DIALOG_BOX`；
  * 识别走 `OcrEngine.recognize_line`（跳过 det/cls），实测单次 10~20ms（本机波动 9~23ms）；
  * 抓图必须主线程（`QScreen.grabWindow` 非线程安全）。
"""
from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import auto_region
import capture
from logger import log
from macro import client_rect_screen, find_target_window

# 识别位置的两个候选（顺序即默认尝试顺序）
WHERE_PANEL = "panel"      # 摆摊界面：面板标题行
WHERE_DIALOG = "dialog"    # 上架弹窗：弹窗左上角徽标
WHERES = (WHERE_PANEL, WHERE_DIALOG)

# 锚点：这行文字必须同时出现「摊」和「位」。OCR 可能把「我/的」读歪，但这两个字
# 是「我的摊位」独有的；滑动窗口实测（±160×±120，2026-11-10）只有真正压在
# 这行字上的框才会读出它们，所以它同时挡住了「别处文字被误判成满摊」的风险。
ANCHOR_CHARS = ("摊", "位")

# 置信度门槛：实测正样本 0.94~1.00，空白/遮挡/糊字 0.18~0.22。
STALL_MIN_SCORE = 0.70

# 分子上限（防 OCR 把噪点读成大数）。摆摊容量只有 8 / 16，留到 64 是宽松上限。
STALL_MAX_SLOTS = 64

# 回放期间的轮询间隔（毫秒）。
#
# v1.9.1 从 250ms 收紧到 120ms：点格子默认是「∞ 一直摆」，一轮上架只有
# 2 次点击（每下约 60ms ≈ 120ms 一轮），250ms 会漏掉 1~2 轮——满摊之后
# 还在继续点，游戏会弹「摊位已满」提示框，后面的点击就落到提示框上了。
# 120ms ≈ 每轮末尾都能查一次；单次识别 10~20ms，主线程占用约 10~15%，
# 「先试上次命中的那一处」稳态下一次只识别一个框，对点击节奏无影响。
POLL_INTERVAL_MS = 120

# 读不出来的原因码（界面据此显示提示）
REASON_OK = ""
REASON_NO_ENGINE = "no_engine"
REASON_NO_TARGET = "no_target"
REASON_NO_WINDOW = "no_window"
REASON_NO_FRAME = "no_frame"
REASON_EMPTY = "empty"
REASON_NO_ANCHOR = "no_anchor"
REASON_NO_COUNT = "no_count"
REASON_LOW_SCORE = "low_score"

_REASON_LABELS = {
    REASON_NO_ENGINE: "识别模型未加载",
    REASON_NO_TARGET: "宏里没有窗口信息",
    REASON_NO_WINDOW: "未找到游戏窗口",
    REASON_NO_FRAME: "抓不到画面",
    REASON_EMPTY: "没读到文字",
    REASON_NO_ANCHOR: "画面里没有摊位计数",
    REASON_NO_COUNT: "没读出 N/M",
    REASON_LOW_SCORE: "识别不可信",
}


def _digits_only(text: str) -> str:
    return "".join(ch for ch in str(text or "") if ch.isdigit())


def looks_like_my_stall(text: str) -> bool:
    """这段 OCR 文本是不是「我的摊位」那一行（锚点判定）。"""
    s = str(text or "")
    return all(ch in s for ch in ANCHOR_CHARS)


def parse_stall_count(text: str) -> Optional[Tuple[int, int]]:
    """OCR 文本 → (分子, 分母)。读不出返回 None。

    容错形态（都是实测见过的）：

        "我的摊位8/8"   → (8, 8)      斜杠正常
        "我的摊位88"    → (8, 8)      斜杠被吞
        "我的摊位878"   → (8, 8)      斜杠读成 7（滑动测试里出现过）
        "我的摊位818"   → (8, 8)      斜杠读成 1
        "我的摊位1616"  → (16, 16)    两位数字、无斜杠
        "我的摊位2/8"   → (2, 8)      未满
        "我的摊位816"   → (8, 6)      未满（8/16 斜杠被吞，落到首尾规则）
        "我的摊位"      → None        计数被遮挡
    """
    s = str(text or "").replace("／", "/").replace("|", "/").replace("｜", "/")
    if "/" in s:
        nums = [n for n in (_digits_only(p) for p in s.split("/")) if n]
        if len(nums) == 2:
            try:
                return int(nums[0]), int(nums[1])
            except ValueError:                   # pragma: no cover - 纯数字串
                return None
        # 斜杠被读成别的形状（切不出两段）→ 交给下面的纯数字规则
    d = _digits_only(s)
    n = len(d)
    if n == 2:                                   # 88     → 8/8
        return int(d[0]), int(d[1])
    if n == 3:                                   # 878    → 8/8（中间当分隔符）
        return int(d[0]), int(d[2])
    if n == 4:                                   # 1616   → 16/16
        return int(d[:2]), int(d[2:])
    if n == 5:                                   # 16716  → 16/16（分隔符占一位）
        return int(d[:2]), int(d[3:])
    return None


def stall_is_full(count: Optional[Tuple[int, int]]) -> bool:
    """分子 == 分母 且 >0 即视为摆满（8/8、16/16 是用户那边的两种真实容量）。"""
    if not count:
        return False
    used, total = int(count[0]), int(count[1])
    return 1 <= used <= STALL_MAX_SLOTS and used == total


@dataclass
class StallRead:
    """一次「摊位计数」读取的完整结果（成功与失败都带原因，便于界面/日志定位）。"""

    text: str = ""
    count: Optional[Tuple[int, int]] = None
    full: bool = False
    score: float = 0.0
    ms: float = 0.0
    reason: str = ""
    where: str = ""       # 命中的是哪一处：panel / dialog（空 = 都没命中）

    @property
    def ok(self) -> bool:
        return self.reason == REASON_OK

    def label(self) -> str:
        """给界面看的一句话（用户验证识别有没有在工作，全靠这一行）。"""
        if self.reason == REASON_OK and self.count:
            return "%d/%d%s" % (self.count[0], self.count[1],
                                "（已满）" if self.full else "")
        return _REASON_LABELS.get(self.reason, self.reason or "未识别")


def read_stall_count(frame, engine) -> StallRead:
    """对一帧「摊位计数」小图做识别 + 判定。**不抓图**，纯逻辑。

    `frame` 为 None（没抓到画面）/ `engine` 为 None（模型没加载）都按读不出处理，
    上层据此**继续播放**（用户 2026-11-10 口径：宁可不误停）。
    """
    read = StallRead()
    if engine is None:
        read.reason = REASON_NO_ENGINE
        return read
    if frame is None or getattr(frame, "size", 0) == 0:
        read.reason = REASON_NO_FRAME
        return read
    t0 = time.perf_counter()
    try:
        text, score, _confs = engine.recognize_line(frame)
    except Exception as e:                       # noqa: BLE001
        read.reason = "error:%s" % type(e).__name__
        read.ms = (time.perf_counter() - t0) * 1000.0
        return read
    read.text = str(text or "")
    read.score = float(score or 0.0)
    read.ms = (time.perf_counter() - t0) * 1000.0
    if not read.text.strip():
        read.reason = REASON_EMPTY
    elif not looks_like_my_stall(read.text):
        read.reason = REASON_NO_ANCHOR
    else:
        read.count = parse_stall_count(read.text)
        if read.count is None:
            read.reason = REASON_NO_COUNT
        elif read.score < STALL_MIN_SCORE:
            # 数读出来了但不可信：仍记下数值供界面显示，但**绝不**据此停下
            read.reason = REASON_LOW_SCORE
        else:
            read.reason = REASON_OK
            read.full = stall_is_full(read.count)
    return read


class StallWatcher:
    """按「目标窗口指纹 + 客户区比例」抓那块小图并识别。

    与 `RushPage` 的价格识别同一套坐标口径：`macro.find_target_window` 找回
    录制时的窗口 → `client_rect_screen` 取客户区物理矩形 →
    `auto_region.from_ratio` 还原像素框 → `capture.grab_physical_rect` 抓图。

    两个候选位置（摆摊界面的面板标题 / 上架弹窗徽标）都会试：**先试上一次命中的
    那一处**，所以稳态下每次只多一次识别（约 10ms）；换页导致那一处读不出时
    再试另一处，命中后把偏好切过去。两处都不行才报失败原因。
    """

    def __init__(self, regions: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        src = dict(regions or {})
        self._regions: Dict[str, Dict[str, Any]] = {
            WHERE_PANEL: dict(src.get(WHERE_PANEL)
                              or auto_region.stall_count_region()),
            WHERE_DIALOG: dict(src.get(WHERE_DIALOG)
                               or auto_region.stall_count_dialog_region()),
        }
        self._target: Optional[Dict[str, Any]] = None
        self._prefer = WHERE_PANEL
        self.last = StallRead(reason=REASON_NO_TARGET)
        # 窗口指纹缓存：`find_target_window` 要 EnumWindows 一遍（实测 1.9ms），
        # 而全自动摆一件要读两三次、摆十件就白花上百毫秒。缓存一个很短的
        # 有效期，用 IsWindow 验活，窗口关掉时立刻失效（绝不拿死句柄抓图）。
        self._hwnd_cache = 0
        self._cache_at = 0.0

    # ---- 目标窗口
    def set_target(self, target: Optional[Dict[str, Any]]) -> None:
        """设定目标窗口指纹（宏里录下来的 `target`）。None = 没窗口信息。"""
        self._target = dict(target) if target else None
        self._prefer = WHERE_PANEL
        self._hwnd_cache = 0
        self._cache_at = 0.0
        self.last = StallRead(
            reason=REASON_NO_FRAME if self._target else REASON_NO_TARGET
        )

    @property
    def has_target(self) -> bool:
        return bool(self._target)

    # 缓存有效期：短到「窗口被拖走 / 关掉」能在一两帧内发现，又长到覆盖一件
    # 道具的整轮（约 400ms 内读 2~3 次）。客户区矩形每次都重新取（只要几微秒）。
    CACHE_TTL_S = 0.35

    def _hwnd(self) -> Optional[int]:
        if not self._target:
            return None
        now = time.monotonic()
        if self._hwnd_cache and now - self._cache_at < self.CACHE_TTL_S:
            try:
                if ctypes.windll.user32.IsWindow(int(self._hwnd_cache)):
                    return int(self._hwnd_cache)
            except Exception:                    # noqa: BLE001
                pass
            self._hwnd_cache = 0                 # 句柄失效 → 重新认窗口
        try:
            found = find_target_window(self._target)
        except Exception as e:                   # noqa: BLE001
            log("stall watch find window failed: %s" % e)
            found = None
        if not (found and found.get("hwnd")):
            # 2026-12-21：指纹没对上（换客户端 / 换窗口类，如 4:3 的 mygame_x64r）
            # → 退一步自动认游戏窗口（与识别高亮 / 前台守卫同一套）。
            try:
                import charm_auto

                fp = charm_auto.auto_game_target()
                if fp:
                    found = find_target_window(fp)
            except Exception as e:               # noqa: BLE001
                log("stall watch auto target failed: %s" % e)
                found = None
        if found and found.get("hwnd"):
            hwnd = int(found["hwnd"])
            self._hwnd_cache = hwnd
            self._cache_at = time.monotonic()
            return hwnd
        self._hwnd_cache = 0
        return None

    def client_rect(self, hwnd: Optional[int] = None) -> Optional[tuple]:
        """客户区在屏幕上的物理像素矩形。传入 hwnd 可复用已解析的窗口。"""
        hwnd = hwnd or self._hwnd()
        if not hwnd:
            return None
        try:
            return client_rect_screen(hwnd)
        except Exception as e:                   # noqa: BLE001
            log("stall watch client rect failed: %s" % e)
            return None

    # ---- 抓图
    def _grab_abs(self, hwnd: int, rect, abs_rect):
        """已换算好的绝对矩形 → 一帧小图（BGR）。抓不到返回 None。"""
        if not hwnd or not rect or not abs_rect:
            return None
        try:
            # 先走窗口捕捉（PrintWindow，被遮挡也不受影响），失败退回截屏。
            rel = (
                abs_rect[0] - rect[0],
                abs_rect[1] - rect[1],
                abs_rect[2] - rect[0],
                abs_rect[3] - rect[1],
            )
            return capture.grab_window_rect(hwnd, rel, abs_rect, capture.dpr_for_window(hwnd))
        except Exception as e:                   # noqa: BLE001
            log("stall watch grab failed: %s" % e)
            return None

    def _grab_with(self, hwnd: int, rect, where: str):
        """按已解析好的窗口/客户区抓 where 那一块（避免每次重复枚举窗口）。"""
        region = self._regions.get(where)
        if not region or not hwnd or not rect:
            return None
        abs_rect = auto_region.from_ratio(region, rect)
        if not abs_rect:
            return None
        return self._grab_abs(hwnd, rect, abs_rect)

    def grab_region(self, region: Dict[str, Any]):
        """抓任意一块「客户区比例」的小图（BGR）。

        给「上架成功」提示窗用：它和摊位 N/M 共用同一个目标窗口、同一套
        `find_target_window` 缓存与客户区换算，不必再开一个抓图器。
        """
        hwnd = self._hwnd()
        if not hwnd:
            return None
        rect = self.client_rect(hwnd)
        if not rect:
            return None
        abs_rect = auto_region.from_ratio(region, rect)
        if not abs_rect:
            return None
        return self._grab_abs(hwnd, rect, abs_rect)

    def grab(self, where: str = WHERE_PANEL):
        """按 where 抓一帧计数小图（BGR）。抓不到返回 None。

        `read()` 会自己解析窗口后走 `_grab_with`，这里只是单次取图的便捷入口。
        """
        hwnd = self._hwnd()
        if not hwnd:
            return None
        return self._grab_with(hwnd, self.client_rect(), where)

    def read(self, engine) -> StallRead:
        """抓图 + 识别 + 判定（两处都试），结果同时记在 `self.last`。

        每轮只枚举窗口一次：`find_target_window` 要遍历顶层窗口，
        两处 × 每次枚举两遍会让轮询成本翻几倍，而这里对时效没这个需求。
        """
        if not self._target:
            self.last = StallRead(reason=REASON_NO_TARGET)
            return self.last
        hwnd = self._hwnd()
        if not hwnd:
            self.last = StallRead(reason=REASON_NO_WINDOW)
            return self.last
        rect = self.client_rect(hwnd)
        if not rect:
            self.last = StallRead(reason=REASON_NO_FRAME)
            return self.last
        order = [self._prefer] + [w for w in WHERES if w != self._prefer]
        failed: Optional[StallRead] = None
        for where in order:
            frame = self._grab_with(hwnd, rect, where)
            if frame is None:
                continue
            read = read_stall_count(frame, engine)
            if read.reason == REASON_OK:
                read.where = where
                self._prefer = where
                self.last = read
                return read
            # 记下"离成功最近"的一次：读到了数但置信度不够 > 完全没有锚点
            if failed is None or _closeness(read) > _closeness(failed):
                failed = read
        if failed is None:
            # 窗口在，但两处都没抓到图（被遮挡/最小化/跨权限）
            self.last = StallRead(reason=REASON_NO_FRAME)
        else:
            self.last = failed
        return self.last


def _closeness(read: Optional[StallRead]) -> int:
    """失败结果的「离成功有多近」，只用于挑一条更有信息量的原因上报。"""
    if read is None:
        return -1
    if read.count is not None:
        return 3
    if read.reason == REASON_LOW_SCORE:
        return 2
    if read.reason == REASON_NO_COUNT:
        return 1
    return 0
