"""「摆临时符」页：按摊位位置（4 列 × 5 行）录制 / 回放上架动作。

需求见 `docs/需求-摆临时符.md`（v1.9.0 由原「按键模拟」页改造，2026-11-10 与用户确认）。

一句话口径：**一格一动作，点一下就一直摆**。
  * 盘面 4 列 × 5 行 = 20 格，格子名就是宏名，`行-列`（`4-4` = 第 4 行第 4 列）；
  * 没录过的格子第二行写「+」：**点一下就开始录**这一格的上架动作，
    再点同一格（或 Ctrl+R）结束保存；
  * 已录过的格子：点一下就开始摆这一格：**一直摆**，
    直到摊位摆满（N/N）自动停、或按 F11（2026-11-11 起；原来是 F10）；
  * 重录：右键格子 →「重新录制」（直接覆盖旧动作，不生成「4-4 (2)」）；
  * 摊位摆满检测：播中每约 80~250ms 读一次「我的摊位 N/M」，**读到 N == M 就停**，
    没有宽限、也不做播前预检。计数是打开界面那一刻的快照，别人买走不会实时减；
    那属于用户自己的事——2026-12-13 用户：「后续有人买走了，我自己手动再摆，
    工具无需关注这点了」。
  * 工具**不认**「上架成功」提示窗，也**不认**上架弹窗那颗按钮写的是「本服上架」
    还是「下架」（2026-12-13 用户：「即便有弹窗也不管，只管 8/8」；「不需要工具
    认识这个按钮」）。所以自动停车点只剩「摊位满」一个，紧急刹车是 F11。

录制/回放内核仍在 `macro.py`（`ClickRecorder` / `MacroPlayer` / `MacroHotkeys`），
本文件只负责界面组织与「格子 ↔ 宏文件」的映射，不碰坐标换算与注入细节。
"""
from __future__ import annotations

from datetime import datetime
import time
from typing import Any, Callable, Dict, Optional, Tuple

from PySide6.QtCore import QPoint, QThread, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import stall_watch
import tab_guard
import capture
import charm_auto
import game_focus
from logger import log
from macro import (
    GUARD_SETTLE_MS,
    GUARD_TAB_TIMEOUT_MS,
    MAX_SPEED,
    MIN_SPEED,
    POSITION_COLS,
    POSITION_ROWS,
    ROUND_OVERHEAD_MS,
    ROUND_TARGET_DEFAULT_MS,
    ROUND_TARGET_MAX_MS,
    ROUND_TARGET_MIN_MS,
    STATE_UNKNOWN,
    ClickRecorder,
    CrossModeError,
    MacroHotkeys,
    MacroPlayer,
    MacroStore,
    auto_speed_for_round,
    client_rect_screen,
    grid_positions,
    macro_duration_ms,
    min_round_ms,
    parse_position,
    plan_replay,
    position_name,
    replay_total_ms,
    resolve_events_for_replay,
    send_click,
)
from ocr_proxy import RemoteOcrEngine

# 格子按钮尺寸：4 列要放得下，又不能让第二行小字被截断
SLOT_W = 146
SLOT_H = 62

# ---- 摆符高亮：聚焦时识别一次（2026-12-21 与「开心的工具箱」同步修 bug）----
# 进窗口 / 窗口回到前台后稍等一点再抓图，让页面与布局先稳定。
PROBE_DELAY_MS = 150
# 同一次聚焦往往连发多个事件（Show + WindowActivate + 托盘恢复），
# 这么短时间内的重复触发只认一次，避免连抓几帧、日志刷屏。
PROBE_COALESCE_S = 0.30
# 游戏窗口**暂时**拿不到（还没开、刚最小化、正在切窗口）时的补认节拍与上限。
# 只补认「抓不到窗口」这一种瞬时失败；一旦抓到帧（不管有没有认出临时符）就停，
# 不是 900ms 周期重扫，摆完也不自动重认（那两处是 2026-12-14 用户否掉的「瞎循环」）。
PROBE_RETRY_MS = 400
PROBE_RETRY_MAX = 15

# 「一直在点但摊位数一直没涨」多久写一句提醒（**不停手**）。
# 2026-12-12 22:19 教训：`我的摊位 N/M` 刷新很懒（一次上架要 280~430ms 才涨，
# 面板被弹窗盖着时更久），按「多久没涨」硬停会把正常的一趟砍掉——那次就停在 5/8。
# 2026-12-13 用户定死：只有「摊位满」才允许自动停，这条只写日志，永不参与停手。
STALL_NO_UPGRADE_WARN_S = 5.0


def _fmt_dur(ms: float) -> str:
    if ms < 1000:
        return f"{ms:.0f} 毫秒"
    return f"{ms / 1000:.1f} 秒"


def _fmt_ms(ms: float) -> str:
    """格子第二行用的短写法：`112ms`（`_fmt_dur` 的「112 毫秒」在卡片上会被挤掉）。"""
    return "%.0fms" % float(ms)


# 开摆前把游戏窗口切到前台：实现已提升为全工具共用（2026-12-14）。
# 「打开很多窗口」时最小化工具窗口会把焦点交给**别的**程序，不是游戏——
# 2026-12-13 用户报障：「点了摆符里面的格子，工具并没有把游戏调用到前台，
# 上上次就点到了其他窗口里面」。所以这里不是「顺手置前」，是**开摆的前置条件**：
# 没把游戏切到前台就这一趟不点（宁可不动，也不能点进别人窗口）。
# 具体做法、重试次数与核实方式见 `src/game_focus.py`（force / FocusGuard）。
def focus_play_window(target) -> Tuple[bool, str, int]:
    """把游戏窗口提到最前并核实它真的是前台。返回 `(ok, 说明, hwnd)`。

    实现走 `game_focus.force()`：先按宏里录的指纹找（exe + 窗口类 + 标题 + 尺寸），
    对不上就自动认游戏窗口（与「识别高亮」同一套，能捕捉就能置前）；找到后
    `AttachThreadInput` 强切 + 核实 `GetForegroundWindow == hwnd`，最多 3 次。

    `ok=False` 时调用方**必须放弃这一趟**：`send_click` 是往当前前台注入的，前台
    不是游戏，点击就落进别的窗口（点开文件、点掉按钮、甚至点到别的游戏客户端）。
    """
    res = game_focus.force(target)
    return (bool(res.ok), str(res.why), int(res.hwnd or 0))


def lister_scene_problem(target) -> str:
    """当前游戏窗口是否可用于摆符。空串 = 可用（或还没找到窗口，交给原流程提示）。

    摆符坐标在 **16:9 与 4:3 两种画面区**上分别标定过（见 `lister_geom.py`）：
      * 16:9 基准 1920×1080：带多开标签栏（1920×1136 → 56px 标签栏）与
        不带标签栏（1920×1080，原生标题栏 / 独立窗口）都按画面区映射；
      * 4:3 基准 1536×1152：用户 2026-12-17 两张实拍（1536×1209，标签栏 57）标定：
        4×5 格中心/格框、摊位计数两框、底栏页签、上架按钮；
      * 侧边聊天面板撑宽客户区 —— 仍按画面区宽度还原。
    9:16 竖屏等**没有标定**的比例：这里直接返回原因，调用方放弃摆符 / 录制 /
    识别——宁可不干活，也不能拿别的比例的坐标乱点（错位可能误点上架/下架）。
    """
    try:
        hwnd = game_focus.resolve_hwnd(target)
    except Exception as e:                       # noqa: BLE001
        log("lister scene resolve window failed: %s" % e)
        return ""
    if not hwnd:
        return ""
    try:
        rect = client_rect_screen(hwnd)
    except Exception:                            # noqa: BLE001
        rect = None
    if not rect:
        return ""
    import scene_geom

    scene = scene_geom.detect_scene(rect)
    if scene is None:
        return (
            "认不出游戏画面比例（窗口可能太小 / 被裁切）："
            "摆符只支持 16:9 与 4:3 画面（带不带多开标签栏都行）"
        )
    if not scene_geom.supports_lister(scene):
        ratio = "9:16" if scene.mode == "9:16" else str(scene.mode or "未知")
        return (
            "当前游戏窗口是 %s 画面：摆符只支持 16:9 与 4:3 画面，"
            "这个比例暂不支持（不会乱点）。请把游戏窗口调成 16:9 或 4:3"
            "（标签页 / 非标签页启动都可以）" % ratio
        )
    return ""


def _clamp_round_target(value: Any) -> float:
    """把「单轮时长上限」钳进 80~200ms（2026-11-20 用户给的可用区间）。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ROUND_TARGET_DEFAULT_MS
    if v != v:                       # NaN
        return ROUND_TARGET_DEFAULT_MS
    return min(ROUND_TARGET_MAX_MS, max(ROUND_TARGET_MIN_MS, v))


def _fmt_time(created: Any) -> str:
    """把宏里存的 ISO 时间（2026-10-24T22:50:31）显示成年月日时分秒。"""
    if not created:
        return "时间未知"
    try:
        return datetime.strptime(str(created), "%Y-%m-%dT%H:%M:%S").strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except Exception:  # noqa: BLE001
        return str(created)


class _StallEngineLoader(QThread):
    """后台等 OCR 子进程把模型读完（2026-11-11）。

    为什么需要它（用户原话）：「OCR 识别可不可以做成异步的？先播放摆符的宏，
    然后后台启动 OCR 识别，启动识别不要阻碍到前台的摆符动作」，并补充
    「我可以容忍 8/8 或者 16/16 摆满了以后一直循环，直到识别模型准备好再开始
    识别到摆满了然后停止」——所以这里只负责等模型就绪，点格子立刻就能开摆；
    模型好了再让轮询接手。

    2026-11-11 晚间改版：引擎从「本进程的 OcrEngine」换成
    `RemoteOcrEngine`（真正的 onnxruntime 在子进程里）。原来同进程加载会
    独占解释器锁 8~19 秒，把界面和摆符点击线程一起冻住（用户实测：点 5-2 只
    点了一下就没反应，Alt+Tab 也切不回工具箱）。现在这个线程只是等管道回包，
    不占 GIL，主线程完全不受影响。

    **抓图仍然只能在主线程**（`QScreen.grabWindow` 非线程安全，与价格 OCR
    同一条规矩）；识别已经搬到子进程，主线程只多一次几毫秒的管道往返。
    """

    done = Signal(bool, str)        # (成功?, 错误文本)

    def __init__(self, engine: "RemoteOcrEngine") -> None:
        super().__init__()
        self._engine = engine

    def run(self) -> None:          # noqa: D401 - QThread 约定
        try:
            self._engine.ensure_loaded()
            self.done.emit(True, "")
        except Exception as e:      # noqa: BLE001
            self.done.emit(False, "%s: %s" % (type(e).__name__, e))


class MacroPage(QWidget):
    """摆临时符页：20 个位置格子，一格一动作。"""

    def __init__(
        self,
        store: MacroStore,
        hotkeys_cfg: Dict[str, str],
        notify: Optional[Callable[[str, str], None]] = None,
        minimize: Optional[Callable[[], None]] = None,
        round_target_ms: float = ROUND_TARGET_DEFAULT_MS,
        on_params_changed: Optional[Callable[[Dict[str, Any]], None]] = None,
        game_window: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.hotkeys_cfg = dict(hotkeys_cfg)
        self._notify_cb = notify          # 托盘气泡：主窗口收起时热键操作也可见
        # 开始录制 / 开始回放时把主窗口最小化，免得挡住游戏（2026-10-24 用户要求）
        self._minimize_cb = minimize
        # 单轮时长上限（config.json: macro_round_target_ms，默认 120ms）。
        # 4×5 全部按这一个上限自动加速：每一格各算自己的倍速，但整轮都 ≤ 它。
        self.round_target_ms = _clamp_round_target(round_target_ms)
        # 「摊位摆满以后停止」和「∞ 无限循环」**固定开启**（2026-12-10 用户：
        # 「这两个选项默认勾选，不要展示了，删掉」）。所以这里不再接 config 里的
        # `macro_stop_when_stall_full`：界面没有开关，行为就该只有一个。
        # 点一下格子 = 一直摆到摊位列满（8/8、16/16）或按停止键。
        self._params_cb = on_params_changed
        # 摆满检测：识别器（抓图+OCR）、OCR 引擎、轮询定时器（见 §下方 _poll_stall）
        # 引擎是**进程外代理**：onnxruntime 在子进程里跑，主进程一行都不 import，
        # 否则 19MB 的 .pyd 被安全软件扫描时会冻住整个程序（见 ocr_proxy 文档）。
        self._stall = stall_watch.StallWatcher()
        self._stall_engine: Optional[RemoteOcrEngine] = None
        # 后台加载线程（2026-11-11）：模型没读进内存时先开摆，读完再查摊位。
        # 必须持强引用：QThread 被 GC 掉而线程还在跑 → qFatal 崩溃。
        self._stall_loader: Optional[_StallEngineLoader] = None
        self._stall_target_ready = False    # 本次回放是否已设过目标窗口
        self._stall_load_failed = False
        self._stall_timer = QTimer(self)
        self._stall_timer.setInterval(stall_watch.POLL_INTERVAL_MS)
        self._stall_timer.timeout.connect(self._poll_stall)
        # 本次回放里是否已经因为摆满停过（防止重复触发/重复弹气泡）
        self._stall_full_hit = False
        # 摊位数「只许涨」守卫（2026-12-12 21:5x 严重事故后加）：见 _guard_stall_count
        self._stall_used_prev: Optional[int] = None
        self._stall_up_at = 0.0
        self._stall_warn_at = 0.0
        self._stall_last_note = ""
        self._stall_drop_note = ""      # 掉数报警去重（2026-12-13：掉数只报警，不停手）
        # 页签守备（v1.12.1，docs/需求-摆符页签守卫.md）：纯抓图 + 饱和度判据，
        # 不依赖识别模型，也没有开关 —— 每轮开头看一眼底栏停在哪个页签。
        self._tab = tab_guard.TabWatcher()
        # 停止原因（只有「摊位已摆满」会写，_on_play_done 用一次即清）
        self._play_stop_note = ""
        # 已经按哪个宏自动算过倍速：同一个宏不重复覆盖用户手动改的值
        self._auto_speed_for: Optional[str] = None
        # 当前正在录的位置（None = 没在录）／上一次播放的位置（Ctrl+P 用）
        self._rec_target: Optional[str] = None
        self._last_name: Optional[str] = None
        self._play_name: Optional[str] = None
        # 预览行显示哪一格的信息
        self._focus_name: Optional[str] = None
        # 排除策略用默认的「按窗口归属判断」（带 z 序）：点在游戏上就是游戏，
        # 点在本程序窗口上才排除。不要用矩形包含判断——主窗口矩形几乎覆盖
        # 整个游戏画面，一旦主窗口被游戏压在后面，游戏点击会被全部误排除。
        self.recorder = ClickRecorder()
        self._player: Optional[MacroPlayer] = None
        # ---- 高亮提示（2026-12-10 用户方案：不自动点击，只「认出该点哪一格」；
        #      2026-12-14 用户「只保留高亮」= 去掉周期重扫；
        #      2026-12-21 同步「每次聚焦到本工具窗口都识别」：聚焦时认一次 +
        #      窗口暂时拿不到时短暂补认，仍不做周期重扫、摆完不自动重认）
        # 游戏窗口统一由「设置 · 通用」给出；本页只负责按它抓图、认道具格。
        self._game_target: Optional[Dict[str, Any]] = (
            dict(game_window) if game_window else None
        )
        # 抓图器懒创建（第一次需要时才认窗口，避免开页就去碰桌面）
        self._probe_scanner: Optional[charm_auto.CharmScanner] = None
        # 图标正/黑册：与全自动共用同一套学习结果（charm_icons\）
        self._book: Optional[charm_auto.IconBook] = None
        # 当前高亮的格子名（如 "4-4"）；None = 没识别到
        self._hint_cell: Optional[str] = None
        self._probe_busy = False
        # 最近一次识别写进状态栏的文案（去抖：只在变了的时候写）
        self._probe_msg = ""
        # 「窗口暂时拿不到」的补认计数 + 单发定时器（不是周期重扫）
        self._probe_retries = 0
        self._probe_last_at = 0.0
        self._probe_retry_timer = QTimer(self)
        self._probe_retry_timer.setSingleShot(True)
        self._probe_retry_timer.timeout.connect(self._probe_retry_tick)
        self._poll = QTimer(self)
        self._poll.setInterval(200)
        self._poll.timeout.connect(self._poll_record)
        # 位置名 → 格子按钮（顺序同 grid_names()）
        self.btns: Dict[str, QPushButton] = {}
        self._build_ui()
        self.refresh_slots()
        # 启动时还没有「当前格」：倍速框先按盘面上第一格已录制的宏填一个真实值，
        # 否则它会一直停在占位的 10——而它现在是只读的，看着就像坏了。
        _first = next(
            (n for n in self.btns if (self.store.load(n) or {}).get("events")), ""
        )
        if _first:
            self._apply_auto_speed(_first, force=True)

    # 2026-11-11 晚删除：这里原来有一句 `QTimer.singleShot(1200,
    # _prewarm_stall_engine)`（启动后自动预热 OCR）。实测它会让刚打开的
    # 主窗口冻 17-19 秒（用户看到「开心的工具箱 (未响应)」），原因是
    # `import onnxruntime` 要 18.5 秒且全程独占解释器锁，连摆符的点击线程
    # 都一起停摆。加载改为点格子时再做，见 _request_stall_engine。

    # ------------------------------------------------------------ 自身窗口排除
    # 判定逻辑在 macro.point_in_own_window（纯 win32 命中测试，可在钩子线程调用）：
    # 点 (x,y) 的最上层窗口属于本进程才排除。这样既不依赖 Qt 坐标（不会被
    # 150% 缩放搞错 1.5 倍），也自带遮挡关系（主窗口被游戏压住时不会误排除）。

    def _notify(self, title: str, body: str) -> None:
        if self._notify_cb is not None:
            try:
                self._notify_cb(title, body)
            except Exception:  # noqa: BLE001
                pass

    def _minimize_self(self) -> None:
        """把主窗口最小化到任务栏（由 main 提供的回调判断可见性）。

        什么时候调用：真正开始录制之后、真正开始回放之后。
        什么时候**不**调用：录制启动失败、回放被拒绝、以及录制/回放结束——
        用户明确要求结束后保持最小化，不自动弹回。
        """
        if self._minimize_cb is None:
            return
        try:
            self._minimize_cb()
        except Exception as e:  # noqa: BLE001
            log("macro minimize failed: %s" % e)

    # ------------------------------------------------------------ 权限
    def _refresh_perm_hint(self) -> None:
        """显示当前权限状态：非管理员时录制/回放对管理员程序无效，必须明说。"""
        try:
            from elevation import is_elevated
        except Exception:  # noqa: BLE001
            return
        try:
            if is_elevated():
                self.lbl_perm.setText(
                    "权限：管理员 —— 可录制/回放以管理员身份运行的程序（游戏）"
                )
                self.lbl_perm.setStyleSheet("color:#2e7d32;")
            else:
                self.lbl_perm.setText(
                    "⚠ 权限：普通用户 —— 以管理员身份运行的程序（如《梦幻西游》）"
                    "里的点击既录不到也点不进去。请在 config.json 保持 "
                    "request_admin=true，或右键「以管理员身份运行」本程序。"
                )
                self.lbl_perm.setStyleSheet("color:#b26a00;")
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _input_blocked():
        """前台程序权限是否高于本进程（高则钩子/注入都会被 Windows 拦掉）。"""
        try:
            from elevation import input_blocked

            return input_blocked()
        except Exception:  # noqa: BLE001
            return False, ""

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        """整页版式（2026-12-10 第三次重绘：用户「画漂亮一点、优雅、简洁」）。

        自上而下三块，都收进圆角卡片里，一条视觉主线：

          ① 页头卡片（`#heroCard`）：左边标题 + 两句说明 + 权限；右边只留说明文字
             （识别全自动、没有按钮）。用户要求「按钮往下挪一点、画漂亮一点」，
             按钮已随后续需求整体下线，卡片保留原有的留白与层级；
          ② 摊位位置：一行控制（右侧「停止」）+ 4×5 盘面；
          ③ 回放参数：单轮上限 + 倍速 + 预览 + 摊位计数。

        2026-12-10 用户：「∞ 无限循环、摊位摆满以后停止这两个选项默认勾选，
        不要展示了，删掉」——两个勾选框连同「次数 / 100 / 1000 / 10000」整行
        一起下线（次数只在「按次数摆」时才有意义，既然一直是无限循环，它就是
        个不生效的摆设）。行为固定为：**一直摆到摊位列满，或按停止键**。
        """
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # ---- ① 页头卡片
        hero = QFrame()
        hero.setObjectName("heroCard")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(20, 16, 20, 16)
        hero_lay.setSpacing(20)

        head = QVBoxLayout()
        head.setSpacing(4)
        t1 = QLabel("摆临时符")
        t1.setObjectName("pageTitle")
        head.addWidget(t1)
        sub = QLabel(
            "%d 行 × %d 列，一格一个位置（「4-4」= 第 4 行第 4 列）。"
            "没录过的格子点一下就开录，再点一次结束；录过的点一下就一直摆。"
            "要重录：右键格子 →「重新录制」。"
            "每次打开窗口、窗口回到前台都会重新认出「现在该摆哪一格」"
            "并点亮它（游戏窗口被挡住也认得出）。"
            "支持 16:9 与 4:3 画面（带 / 不带多开标签栏均可）；"
            "其它比例暂未标定，遇到会自动停手不乱点。"
            % (POSITION_ROWS, POSITION_COLS)
        )
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        head.addWidget(sub)
        # 权限状态（决定「游戏里的点击能不能录到/点进去」的关键）
        self.lbl_perm = QLabel("")
        self.lbl_perm.setObjectName("hint")
        self.lbl_perm.setWordWrap(True)
        head.addWidget(self.lbl_perm)
        self._refresh_perm_hint()
        head.addStretch(1)

        # 2026-12-10 用户：「把重新识别按钮删掉」——识别自动跑，页头只留说明文字。
        # 2026-12-21：每次聚焦到本工具窗口（打开 / 回到前台 / 从最小化恢复 /
        # 托盘恢复）都自动认一次（`probe_on_focus`），仍然没有周期重扫、摆完不重认。
        hero_lay.addLayout(head, 1)

        root.addWidget(hero)

        # ---- ② 摊位位置
        pos_box = QGroupBox("摊位位置")
        pos_lay = QVBoxLayout(pos_box)
        # 边距全部交给 QSS 的 QGroupBox padding：布局自身再留 9px 会叠加，
        # 标题下空出一大片。
        pos_lay.setContentsMargins(0, 0, 0, 0)
        pos_lay.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        # 2026-12-10 用户：录制模式勾选框删掉（「勾了以后点格子还是录，反人类」）。
        # 现在由格子自己区分：没录过的（第二行「+」）点一下开录，录过的点一下开摆；
        # 重录走右键「重新录制」。这里只留右侧的停止按钮。
        top_row.addStretch(1)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setEnabled(False)
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.clicked.connect(self.stop_play)
        top_row.addWidget(self.btn_stop)
        pos_lay.addLayout(top_row)

        grid_host = QGridLayout()
        grid_host.setHorizontalSpacing(10)
        grid_host.setVerticalSpacing(10)
        for row, col in grid_positions():
            name = position_name(row, col)
            btn = QPushButton(name)
            btn.setObjectName("slotBtn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumSize(SLOT_W, SLOT_H)
            # 横向可拉伸、纵向固定高度：卡片拉宽时四列一起变宽，不会右侧空一片
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, n=name: self._slot_menu(n, pos)
            )
            btn.clicked.connect(lambda _=False, n=name: self._on_slot_clicked(n))
            # 4 列 × 5 行：与游戏摆摊面板同向（行在上，列在左）
            grid_host.addWidget(btn, row - 1, col - 1)
            self.btns[name] = btn
        for _c in range(POSITION_COLS):
            grid_host.setColumnStretch(_c, 1)
        pos_lay.addLayout(grid_host)

        # 非「行-列」命名的宏：不显示也不删，只报个数
        self.lbl_others = QLabel("")
        self.lbl_others.setObjectName("hint")
        self.lbl_others.setWordWrap(True)
        pos_lay.addWidget(self.lbl_others)
        root.addWidget(pos_box)

        # ---- ③ 回放参数（一行调参 + 两行说明）
        par_box = QGroupBox("回放参数")
        par_lay = QVBoxLayout(par_box)
        par_lay.setContentsMargins(0, 0, 0, 0)      # 同 pos_lay：边距交给 QSS padding
        par_lay.setSpacing(6)

        tune = QHBoxLayout()
        tune.setSpacing(8)
        # 「单轮」是**唯一**的调节旋钮，倍速只是它的换算结果（只读）
        lbl_round = QLabel("单轮上限")
        lbl_round.setMinimumWidth(54)
        tune.addWidget(lbl_round)
        self.spin_round = QSpinBox()
        self.spin_round.setRange(int(ROUND_TARGET_MIN_MS), int(ROUND_TARGET_MAX_MS))
        self.spin_round.setSingleStep(5)
        self.spin_round.setSuffix(" ms")
        self.spin_round.setValue(int(round(self.round_target_ms)))
        self.spin_round.setFixedWidth(88)
        self.spin_round.setToolTip(
            "4 列 × 5 行**所有格子**统一按这个上限加速：\n"
            "每一格按自己录了多少次点击各算倍速，但播完**一轮**不超过这个毫秒数。\n"
            "这个数是「真实一轮」：里面已扣掉每轮的页签检查 + 注入开销"
            "（%g ms），所以宏本身会再快一点。\n"
            "可调范围 80~200ms；格子第二行显示的就是宏本身会跑多久。" % ROUND_OVERHEAD_MS
        )
        self.spin_round.valueChanged.connect(self._on_round_target_changed)
        tune.addWidget(self.spin_round)
        tune.addSpacing(12)
        lbl_speed = QLabel("倍速")
        lbl_speed.setFixedWidth(32)
        tune.addWidget(lbl_speed)
        self.spin_speed = QSpinBox()
        self.spin_speed.setRange(MIN_SPEED, MAX_SPEED)
        self.spin_speed.setValue(10)     # 占位值：有已录制的格子时会被真实倍速覆盖
        self.spin_speed.setFixedWidth(70)
        self.spin_speed.setReadOnly(True)
        self.spin_speed.setButtonSymbols(QSpinBox.NoButtons)
        self.spin_speed.setFocusPolicy(Qt.NoFocus)
        self.spin_speed.setToolTip(
            "按「单轮上限」自动反算，每一格各算各的（只读）。\n"
            "想改节奏请改左边的单轮上限，不要在这里改。"
        )
        tune.addWidget(self.spin_speed)
        self.lbl_speed_hint = QLabel("× 自动（按每一格自己算）")
        self.lbl_speed_hint.setObjectName("hint")
        tune.addWidget(self.lbl_speed_hint)
        tune.addStretch(1)
        par_lay.addLayout(tune)

        self.lbl_preview = QLabel("选中一格后，这里显示它一轮要多久")
        self.lbl_preview.setObjectName("hint")
        self.lbl_preview.setWordWrap(True)
        par_lay.addWidget(self.lbl_preview)

        # 摊位计数（原「摊位摆满以后停止」那一行的右侧状态）。开关下线了，这行
        # 只留读数：摆的时候每 0.12 秒刷一次「识别：5/8」，摆满当场写「（已满）」。
        self.lbl_stall = QLabel("点格子开始摆时加载识别模型（不卡界面）")
        self.lbl_stall.setObjectName("hint")
        self.lbl_stall.setWordWrap(True)
        self.lbl_stall.setToolTip("最近一次识别到的摊位计数；播放中每 0.12 秒刷新一次")
        par_lay.addWidget(self.lbl_stall)
        root.addWidget(par_box)

        # ---- 状态
        self.lbl_status = QLabel("就绪")
        self.lbl_status.setObjectName("subtitle")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)
        root.addStretch(1)

    # ------------------------------------------------------------ 热键
    def hotkey_bindings(self) -> Dict[str, Callable[[], None]]:
        """本页热键表：组合键 → 回调（供 HotkeyRouter 按页分发）。"""
        return {
            self.hotkeys_cfg.get("record", "ctrl+r"): self.toggle_record,
            self.hotkeys_cfg.get("play", "ctrl+p"): self.play,
            self.hotkeys_cfg.get("stop", "f11"): self.stop_play,
        }

    def start_hotkeys(
        self, app=None, host=None, router=None, page: int = 0
    ) -> Dict[str, str]:
        """注册全局热键（win32 优先），返回各热键实际注册方式。

        router 不为空时**不再自己注册**，只把「组合键 → 回调」交给
        HotkeyRouter 统一注册并按当前页分发。原因（2026-10-30）：
        Ctrl+R 在「摆临时符」和「抢非珍品」两页都要用，各注册一次
        RegisterHotKey 必然一方失败（1409 键被占用），表现为「在抢非珍品页
        按 Ctrl+R 没反应」；同一位置在不同页是不同动作（如 F11 在摆符页 = 停回放，
        在抢非珍品页 = 停刷新），只有集中注册才能按页分流。
        """
        bindings = self.hotkey_bindings()
        if router is not None:
            for combo, cb in bindings.items():
                router.bind(page, combo, cb)
            return {}
        self._hotkeys = MacroHotkeys()
        methods = self._hotkeys.start(bindings, app=app, host=host)
        # 注册方式（win32 / pynput）由 main 统一记日志：裸键如 f11 走 pynput 监听，
        # 带修饰键走 win32，两者行为不同，排查时以 runtime.log 为准
        for combo, method in methods.items():
            if method == "failed":
                self._notify(
                    "摆临时符热键注册失败",
                    f"{combo} 被其他程序占用，请到 config.json 修改 macro_hotkey_*",
                )
        return methods

    # ------------------------------------------------------------ 盘面刷新
    def refresh_slots(self, focus: str = "") -> None:
        """按 `macros` 目录重建 20 个格子的外观与可点状态。

        三种状态：未录制（第二行「+」，点一下开始录）、已录制（正常，点一下开摆）、
        录制中（金色）。播放中整盘锁住。
        """
        by_name = {str(m.get("name") or ""): m for m in self.store.list_macros()}
        playing = self._is_playing()
        for name, btn in self.btns.items():
            macro = by_name.get(name)
            events = list((macro or {}).get("events") or [])
            recording = name == self._rec_target
            # 这一格按「单轮上限」加速后会跑多久（2026-11-20）：每一格各算各的倍速，
            # 所以必须逐格算，不能拿全局那一个倍速去乘。
            speed = auto_speed_for_round(events, self._round_budget_ms()) if events else 0
            round_ms = replay_total_ms(events, speed) if speed > 0 else 0.0
            if recording:
                text = "%s\n● 录制中 %d" % (name, len(self.recorder.events))
            elif events:
                text = "%s\n%d 次 · %s" % (
                    name, len(events),
                    _fmt_ms(round_ms) if round_ms > 0 else "—",
                )
            else:
                # 空格子：第二行只写「+」，点一下就开始录（2026-12-10 用户口径）
                text = "%s\n+" % name
            btn.setText(text)
            flag = "true" if recording else "false"
            # 动态属性变了才重刷样式（录制中每 200ms 刷一次，别每次都 unpolish）
            if btn.property("recording") != flag:
                btn.setProperty("recording", flag)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
            # 录制中只留目标格可点：其它格灰掉，避免误点误录
            if self._rec_target:
                enabled = not playing and recording
            else:
                # 没录过的格子也可点（点下去就开始录），播放中整盘锁住
                enabled = not playing
            btn.setEnabled(enabled)
            tip = name
            if events:
                extra = ""
                if speed > 0:
                    extra = "，原始 %s → 单轮 %s（%d 倍，上限 %g ms）" % (
                        _fmt_dur(macro_duration_ms(events)),
                        _fmt_dur(round_ms), speed, self.round_target_ms,
                    )
                elif len(events) < 2:
                    extra = "（只有 1 次点击，没有间隔可压缩）"
                tip += "（已录 %d 次点击%s；点它就一直摆到摊位列满）" % (
                    len(events), extra,
                )
            else:
                tip += "（未录制：点它开始录这一格）"
            btn.setToolTip(tip)
            if focus and name == focus:
                btn.setFocus(Qt.OtherFocusReason)

        others = [n for n in by_name if not parse_position(n)]
        if others:
            shown = "、".join(sorted(others)[:6]) + ("…" if len(others) > 6 else "")
            self.lbl_others.setText(
                "另有 %d 个不是「行-列」命名的宏未显示（%s）；文件仍在 macros 目录，"
                "不会被动到。" % (len(others), shown)
            )
        else:
            self.lbl_others.setText("")

    # ------------------------------------------------ 高亮提示（认出该摆哪一格，聚焦时认一次）
    #
    # 2026-12-10 用户弃用「自动点击摆符」方案，改成：「像 OBS 那样窗口捕捉，游戏
    # 不在前台也照样看；点到摆符页就认出第一个可摆的临时符，把工具里对应的格子
    # 点亮，我自己点那一格」。
    #
    # 所以这一页**不再自动往游戏里点击**：识别只读画面，动作全部由用户点格子触发。

    def set_game_window(self, target: Optional[Dict[str, Any]]) -> None:
        """设置里换了「游戏窗口」→ 重认窗口、重新识别。"""
        self._game_target = dict(target) if target else None
        if self._probe_scanner is not None:
            self._probe_scanner.set_target(self._game_target)
        self._clear_hint()
        if self.isVisible():
            self.probe_on_focus("game_window")

    def _scanner(self) -> charm_auto.CharmScanner:
        if self._probe_scanner is None:
            self._probe_scanner = charm_auto.CharmScanner()
        if not self._game_target:
            self._game_target = charm_auto.auto_game_target()
        self._probe_scanner.set_target(self._game_target)
        if not self._probe_scanner.resolve():
            raise RuntimeError("没找到游戏窗口")
        return self._probe_scanner

    def _icon_book(self) -> charm_auto.IconBook:
        if self._book is None:
            self._book = charm_auto.IconBook(charm_auto.icon_mem_dir())
            self._book.load()
        return self._book

    def showEvent(self, event) -> None:           # noqa: N802 - Qt 约定
        super().showEvent(event)
        # 启动时窗口显示 / 从托盘恢复 → 认一次并点亮该摆的那一格。
        # 不挂周期定时器：摆完不自动重认，列表前移后高亮过期由人眼看、按 F11 停。
        QTimer.singleShot(PROBE_DELAY_MS, self._probe_on_show)

    def hideEvent(self, event) -> None:           # noqa: N802 - Qt 约定
        super().hideEvent(event)
        # 托底到托盘：停掉还没跑完的「窗口暂时拿不到」补认（它不是周期重扫）。
        self._probe_retry_timer.stop()
        self._probe_retries = 0
        self._probe_last_at = 0.0     # 再显示时一定重新识别，不被上一次聚焦的去抖挡住

    def _probe_on_show(self) -> None:
        """showEvent 的延时回调（走统一入口，保证显示状态 / 播放状态都检查）。"""
        self.probe_on_focus("show")

    def probe_on_focus(self, reason: str = "focus") -> None:
        """**每次聚焦到本工具窗口**时重新识别一次，并把该摆的格子点亮。

        触发时机（2026-12-21 与「开心的工具箱」同步）：
          * 打开软件、窗口第一次显示（`showEvent`，即本工具唯一的页面）；
          * 主窗口重新回到前台 / 从最小化恢复（`MainWindow.window_activated`）；
          * 托盘「显示主窗口」/ 启动 `show_main()`；
          * 换了「游戏窗口」（`set_game_window`）。

        仍然**不做** 900ms 周期重扫、摆完也不自动重认 —— 那是 2026-12-14 用户
        否掉的「瞎循环」。只在「聚焦」这一刻认一次；窗口暂时拿不到（还没启动 /
        刚最小化）时由单发定时器补认几次，拿到帧立刻停。
        """
        if not self.isVisible():
            return
        if self._is_playing() or self.recorder.running:
            return
        now = time.monotonic()
        if now - self._probe_last_at < PROBE_COALESCE_S:
            return                       # 同一次聚焦的重复事件，不重复抓图
        self._probe_last_at = now
        self._probe_retry_timer.stop()
        self._probe_retries = 0
        self._probe_target(reason=reason)

    def _schedule_probe_retry(self) -> None:
        """窗口暂时不可用 → 稍后补认一次；有上限，不是周期重扫。"""
        if self._probe_retries >= PROBE_RETRY_MAX:
            return
        self._probe_retries += 1
        self._probe_retry_timer.start(PROBE_RETRY_MS)

    def _probe_retry_tick(self) -> None:
        if not self.isVisible() or self._is_playing() or self.recorder.running:
            return
        self._probe_target(reason="retry")

    def _clear_hint(self) -> None:
        self._set_hint_cell(None)

    def _set_hint_cell(self, name: Optional[str]) -> None:
        """点亮某一格（property hint=true，样式在 QSS 里）。"""
        if name == self._hint_cell:
            return
        self._hint_cell = name
        for n, btn in self.btns.items():
            want = n == name
            if bool(btn.property("hint")) != want:
                btn.setProperty("hint", want)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

    def _probe_target(self, reason: str = "") -> None:
        """抓一次游戏画面，认「第一个可摆的临时符」在哪一格，并点亮工具里那一格。

        抓图走**窗口捕捉**（`capture.grab_window_client` / PrintWindow），所以游戏
        被别的窗口挡住、主窗口在最前面也照样能认。判据：颜色只说「能不能点」，
        图标只说「像不像临时符」（相对分数线，见 `CHARM_PICK_MIN`），黑册一票否决。

        没有任何手动入口（2026-12-10 用户：「把重新识别按钮删掉」）；状态栏文案只在
        **变化时**写一次。窗口暂时拿不到（游戏还没开 / 刚最小化）时返回前会排一次
        单发补认（`PROBE_RETRY_MS`，最多 `PROBE_RETRY_MAX` 次），拿到帧就停。
        """
        if self._probe_busy or self._is_playing() or self.recorder.running:
            return
        problem = lister_scene_problem(self._game_target)
        if problem:
            self._probe_retry_timer.stop()
            self._probe_retries = 0
            self._clear_hint()
            self._say_probe(problem)
            log("macro probe blocked (scene): %s" % problem)
            return
        self._probe_busy = True
        try:
            msg = ""
            try:
                scanner = self._scanner()
            except Exception:                  # noqa: BLE001
                if not self._probe_retries:
                    log("macro probe wait window: 没找到可用游戏窗口（%s），稍后补认"
                        % (reason or "focus"))
                self._clear_hint()
                self._say_probe("没找到游戏窗口：先在「设置 · 通用 → 游戏窗口」里选一下")
                self._schedule_probe_retry()
                return
            frame = scanner.grab_grid()
            if frame is None:
                if not self._probe_retries:
                    log(
                        "macro probe grab failed: 窗口捕捉拿不到画面（%s）"
                        % (capture.window_grab_error()
                           or "多半是被最小化 / 跨权限被拦")
                    )
                self._clear_hint()
                self._say_probe(
                    "抓不到游戏画面：确认游戏没最小化；"
                    "若一直不行，在「设置 · 通用」里重新选一次游戏窗口"
                )
                self._schedule_probe_retry()
                return
            # 已经拿到游戏帧了：窗口是好的，不再补认（后面认没认出临时符都不补）
            self._probe_retry_timer.stop()
            self._probe_retries = 0
            # 4:3 用专用图标抠图比例（scanner.mode 在抓图那一刻按当前窗口比例设置）
            scan = charm_auto.scan_grid(
                frame, book=self._icon_book(),
                mode=getattr(scanner, "mode", "16:9") or "16:9",
            )
            cell = scan.pick()
            detail = "，".join(
                "%d-%d:%.2f" % (r + 1, c + 1, scan.scores.get((r, c), 0.0))
                for r, c in sorted(scan.candidates)
            )
            if cell is None:
                self._clear_hint()
                if scan.vetoed and not scan.cells:
                    msg = "认出来的都是别的道具（黑册挡了 %d 格）" % scan.vetoed
                elif not scan.cells:
                    msg = "右侧没有蓝色道具 —— 确认停在「我要出售 · 道具」页"
                else:
                    msg = "这一帧没认出临时符（蓝格 %d 个，最高相似 %.2f）" % (
                        scan.cells, scan.top)
                self._say_probe(msg)
                log("macro probe miss: %s；候选=%s" % (msg, detail or "无"))
                return
            name = position_name(cell[0] + 1, cell[1] + 1)
            self._set_hint_cell(name)
            msg = "识别到第一个临时符在 %s —— 点亮起来的那一格就开始摆" % name
            self._say_probe(msg)
            # **每个候选格连同分数**都写进日志：下次再出现「点亮错了」，一眼能看出
            # 是「那格没进候选（分数不够）」还是「候选顺序不对」。
            log(
                "macro probe hint: %s（蓝格 %d / 候选 %d / 黑册挡 %d / 最高 %.2f）"
                "候选=%s（触发=%s）"
                % (name, scan.cells, scan.charm, scan.vetoed, scan.top,
                   detail or "无", reason or "focus")
            )
        finally:
            self._probe_busy = False

    def _say_probe(self, text: str) -> None:
        """识别相关的状态栏文案：只在内容变了的时候写。"""
        if text == self._probe_msg:
            return
        self._probe_msg = text
        self.lbl_status.setText(text)

    # ------------------------------------------------------------ 录制
    def toggle_record(self) -> None:
        """Ctrl+R：结束当前录制（没有在录时只提示，不猜你要录哪一格）。"""
        if self.recorder.running:
            self._finish_record()
            return
        self.lbl_status.setText(
            "点一个没录过的格子（或右键「重新录制」）开始录，再按 %s 结束"
            % self.hotkeys_cfg.get("record", "ctrl+r").upper()
        )

    # ------------------------------------------------------------ 格子点击
    def _on_slot_clicked(self, name: str) -> None:
        if self._rec_target == name:
            self._finish_record()
            return
        if self.recorder.running:
            self.lbl_status.setText(
                "正在录 %s，先结束它（再点那一格或按 %s）"
                % (self._rec_target, self.hotkeys_cfg.get("record", "ctrl+r").upper())
            )
            return
        if self._is_playing():
            self.lbl_status.setText("正在摆，先按 F11 停下再改")
            return
        # 空格子（第二行「+」）：点一下就开始录这一格；录过的点一下就一直摆。
        # 不再有「录制模式」勾选框 —— 勾了以后还得手动取消，反人类（2026-12-10）。
        if not (self.store.load(name) or {}).get("events"):
            self._start_record(name)
            return
        # 点哪一格就摆哪一格，与高亮无关（2026-12-14 用户：「只保留高亮」）。
        self.play_slot(name)

    def _slot_menu(self, name: str, pos: QPoint) -> None:
        """右键菜单：播放 / 重录 / 删除这一格（用户 2026-11-10 选定）。"""
        btn = self.btns.get(name)
        if btn is None or self._is_playing() or self.recorder.running:
            return
        has = bool((self.store.load(name) or {}).get("events"))
        menu = QMenu(self)
        act_play = menu.addAction("摆这一格（一直摆到摆满）")
        act_play.setEnabled(has)
        act_rec = menu.addAction("重新录制" if has else "录制这一格")
        act_del = menu.addAction("删除这一格的动作")
        act_del.setEnabled(has)
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen is act_play:
            self.play_slot(name)
        elif chosen is act_rec:
            self._start_record(name)
        elif chosen is act_del:
            self._delete_slot(name)

    def _delete_slot(self, name: str) -> None:
        if QMessageBox.question(
            self, "删除动作", f"确定删除「{name}」这一格的动作吗？\n"
            "（只删这一格的宏文件，其它格不受影响）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        if self.store.delete(name):
            log("macro slot deleted: %s" % name)
            self.lbl_status.setText("已删除「%s」的动作" % name)
        if self._last_name == name:
            self._last_name = None
        if self._focus_name == name:
            self._focus_name = None
        self.refresh_slots()
        self._update_preview()

    # ------------------------------------------------------------ 录制
    def _start_record(self, name: str) -> None:
        if self._is_playing():
            self.lbl_status.setText("正在摆，不能录制")
            return
        # 录制期间不抓图：停掉可能还在排队的窗口补认
        self._probe_retry_timer.stop()
        self._probe_retries = 0
        problem = lister_scene_problem(self._game_target)
        if problem:
            self.lbl_status.setText("不能录制：%s" % problem)
            self._notify("不能录制", problem)
            log("macro record aborted (scene): %s" % problem)
            return
        blocked, reason = self._input_blocked()
        self.recorder.start()
        if self.recorder.error:
            self.lbl_status.setText("录制启动失败：%s" % self.recorder.error)
            self._notify("录制启动失败", self.recorder.error)
            self.refresh_slots()
            return
        self._rec_target = name
        self._poll.start()
        self.refresh_slots()
        if blocked:
            # 仍允许录制（用户可能本来就要录别的窗口），但必须当场讲清风险
            self.lbl_status.setText(
                "正在录 %s…（当前前台程序权限更高，它的点击录不到）" % name
            )
            self._notify("开始录制 · 权限不足", reason)
        else:
            self.lbl_status.setText(
                "正在录 %s…（点击左/右键即被记录；再点这一格或按 %s 结束）"
                % (name, self.hotkeys_cfg.get("record", "ctrl+r").upper())
            )
            self._notify(
                "开始录制 " + name,
                "点击左/右键即被记录；再点这一格或按 %s 结束"
                % self.hotkeys_cfg.get("record", "ctrl+r").upper(),
            )
        # 录制已经真正跑起来了才最小化：失败时不闪窗口
        self._minimize_self()
        # 录制本身不注入点击，但用户接着就要点游戏：同样把游戏顶到前台，
        # 免得他先点到的还是别的窗口（失败不拦录制，只是少一次便利）。
        time.sleep(game_focus.FOCUS_SETTLE_S)
        ok, why, _hwnd = focus_play_window(self._game_target)
        if not ok:
            log("macro record focus game: %s" % why)

    def _poll_record(self) -> None:
        if self.recorder.running:
            name = self._rec_target or "?"
            self.lbl_status.setText(
                "正在录 %s…（已录 %d 次点击，钩子共收到 %d 次）"
                % (name, len(self.recorder.events), self.recorder.seen)
            )
            self.refresh_slots()

    def _finish_record(self) -> None:
        self._poll.stop()
        events = self.recorder.stop()
        seen, skipped = self.recorder.seen, self.recorder.skipped
        name = self._rec_target
        self._rec_target = None
        if not name:
            self.refresh_slots()
            return
        if not events:
            # 一次都没录到：只报原因，**不覆盖**该格原有动作
            if seen == 0:
                blocked, reason = self._input_blocked()
                msg = (
                    "录制结束：鼠标钩子一次事件都没收到。"
                    + (reason if blocked else
                       "请确认点击发生在目标窗口内；若目标程序是游戏，"
                       "请让本工具以管理员身份运行后再录。")
                )
            else:
                msg = (
                    f"录制结束：钩子收到 {seen} 次点击，"
                    f"其中 {skipped} 次落在本程序窗口内已排除，未保存"
                )
            self.lbl_status.setText(msg)
            self._notify("录制结束", msg)
            log("macro record empty: seen=%d skipped=%d" % (seen, skipped))
            self.refresh_slots()
            return
        macro: Dict[str, Any] = {
            "name": name,
            "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "events": events,
        }
        # 目标窗口指纹 + 每条事件的相对偏移：窗口被拖动后回放仍能对上
        if self.recorder.target:
            macro["target"] = self.recorder.target
        # overwrite=True：一格一动作，重录就是覆盖，绝不生成「4-4 (2)」
        saved = self.store.save(macro, overwrite=True)
        self._last_name = saved
        self._focus_name = saved
        # 强制按刚录的宏重算倍速（同名的旧记录不该挡住这次的计算）
        self._auto_speed_for = None
        self.refresh_slots(focus=saved)
        speed = self._apply_auto_speed(saved, force=True)
        self._update_preview()
        dur = macro_duration_ms(events)
        msg = (
            f"已保存「{saved}」（{_fmt_time(macro['created'])}）："
            f"{len(events)} 次点击，原始时长 {_fmt_dur(dur)}"
        )
        if speed:
            msg += (
                f"；单轮上限 {self.round_target_ms:g} ms → 自动 {speed} 倍"
                f"（宏一轮 {replay_total_ms(events, speed):.0f} 毫秒 + 每轮开销 "
                f"{ROUND_OVERHEAD_MS:g} 毫秒）"
            )
        else:
            msg += "；只有 1 次点击，无法反算倍速，保持当前设置"
        if skipped:
            msg += f"（另有 {skipped} 次落在本程序窗口内已排除）"
        if macro.get("target"):
            msg += (
                f"；已记录目标窗口 {macro['target'].get('exe') or '（未识别进程名）'}"
                "，拖动游戏窗口后回放会自动跟着走"
            )
        else:
            msg += "；未识别到目标窗口，本格只能按屏幕坐标回放（拖窗口会错位）"
        self.lbl_status.setText(msg)
        self._notify("动作已保存 " + saved, msg)

    # ------------------------------------------------------------ 播放
    def _is_playing(self) -> bool:
        return self._player is not None and self._player.isRunning()

    def _dispose_player(self) -> None:
        """等回放线程真正退出，再丢掉 Python 引用。

        **为什么必须等**：把 `self._player` 置 None 会让 PySide6 立刻析构那个
        QThread；若此刻线程仍在运行，Qt 直接
        `qFatal("QThread: Destroyed while thread is still running")` → 进程 abort
        （Windows 异常码 0xc0000409，界面上就是"程序突然消失"）。

        2026-10-24 23:26 实测崩溃正是这条：清理动作原本写在 `_on_play_done` 里，
        而该槽连的是 `finished_play` —— 那个信号在 `run()` **内部**最后一 echo
        发出，此刻线程还没退出，清引用就踩中了窗口期。属于竞速型偶发崩溃：
        宏很短（几毫秒播完）时最容易撞上。
        """
        p = self._player
        if p is None:
            return
        try:
            if p.isRunning():
                p.stop_play()
            p.wait(3000)      # finished 已发出时立即返回；异常兜底防死等
        except Exception:     # noqa: BLE001
            pass
        self._player = None   # 线程已结束，此刻析构才是安全的

    def _on_player_finished(self) -> None:
        """QThread.finished：线程真正退出后才释放引用（唯一清理入口）。"""
        self._dispose_player()

    def play(self) -> None:
        """Ctrl+P：重播上一次操作过的那一格（不常用，只保留热键位）。"""
        if self.recorder.running:
            self.lbl_status.setText("正在录制，先结束录制再播放")
            return
        if self._last_name:
            self.play_slot(self._last_name)
        else:
            self.lbl_status.setText("先在格子上点一次（或先录一格）")

    def play_slot(self, name: str) -> None:
        """点格子：摆这一格，**一直摆**到摊位列满（8/8、16/16）或按停止键。

        2026-11-10 用户口径：「点一下就该一直摆到 8/8 / 16/16」。
        2026-12-10 用户再次明确：「我点击了，怎么只播放一次了？不应该是播放到
        8/8 才停止？」—— 高亮格也只摆「这一格的动作」，循环行为与普通格完全一致。
        高亮在窗口显示 / 重新聚焦时认一次，摆完**不**自动重认（2026-12-14 用户：
        「只保留高亮」，别把「摆完自动跟随」加回来）。
        """
        if self.recorder.running:
            self.lbl_status.setText("正在录制，先结束录制再播放")
            return
        if self._is_playing():
            self.lbl_status.setText("已经在摆了（按 F11 可停）")
            return
        # 要开摆了：停掉还没跑完的「窗口暂时拿不到」补认，别在回放期间抓图
        self._probe_retry_timer.stop()
        self._probe_retries = 0
        macro = self.store.load(name)
        if not macro or not macro.get("events"):
            self.lbl_status.setText("「%s」还没有录动作" % name)
            self.refresh_slots()
            return
        # 画面比例守卫（2026-12-17）：16:9 与 4:3 均已标定（含带/不带标签栏）；
        # 9:16 等其它比例直接拒绝（不乱点）。
        problem = lister_scene_problem(self._game_target or macro.get("target"))
        if problem:
            self.lbl_status.setText("没开摆：%s" % problem)
            self._notify("没开摆", problem)
            log("macro play aborted (scene): %s" % problem)
            return
        # 不做「摆满了就不摆」的播前预检：面板上的「我的摊位 N/M」是打开界面
        # 那一刻的快照，别人买走你的货不会实时减（2026-12-10 用户实测）。满了也
        # 照常开摆，播中一旦读到 N == M 就停；买走造成的那点差额由用户自己补。
        # 关键一步：把「相对录制时窗口」的偏移换算到目标窗口**现在**的位置。
        # 同比例平移/缩放；跨比例时用当前比例的标定格中心+上架按钮重合成两击。
        try:
            events, note = resolve_events_for_replay(
                macro["events"], macro.get("target"), slot_name=name
            )
        except CrossModeError as e:
            self.lbl_status.setText("没开摆：%s" % e)
            self._notify("没开摆", str(e))
            log("macro play aborted (cross-mode): %s" % e)
            return
        # 开播前无条件重算倍速：用户可能刚改过「单轮上限」、或这一格刚被重录
        speed = self._apply_auto_speed(name, force=True) or int(self.spin_speed.value())
        loop = True                     # 一直摆到摊位列满（界面上没有开关）
        count = 1
        schedule = plan_replay(events, float(speed), count)
        round_ms = replay_total_ms(events, float(speed))
        if len(events) <= 1:
            pace = "只有 1 次点击，无需加速"
        elif speed > 0:
            pace = (f"{speed} 倍（单轮上限 {self.round_target_ms:g} ms，"
                    f"宏 {self._round_budget_ms():g} ms + 每轮开销 "
                    f"{ROUND_OVERHEAD_MS:g} ms）")
        else:
            pace = "无法反算倍速"
        round_txt = _fmt_dur(round_ms) if round_ms > 0 else "无间隔"
        when = _fmt_time(macro.get("created"))
        stop_key = self.hotkeys_cfg.get("stop", "f11").upper()
        head = (
            f"正在摆「{name}」（录制于 {when}）…一直摆到摊位列满"
            f"（8/8 / 16/16）或按 {stop_key}，"
            f"一轮 {len(schedule)} 次点击、{round_txt} · {pace}"
        )
        # ① 先最小化本程序，② 再把游戏窗口切到前台并**核实**。
        #    「打开很多窗口」时最小化只会把焦点交给**别的**程序（不是游戏），
        #    2026-12-13 用户报障：「点了摆符里面的格子，工具并没有把游戏调用到前台，
        #    上上次就点到了其他窗口里面」。所以置前是**开摆的前置条件**：
        #    没切过去就这一趟一个点都不发，绝不在别人窗口上乱点。
        self._minimize_self()
        time.sleep(game_focus.FOCUS_SETTLE_S)
        ok, why, hwnd = focus_play_window(macro.get("target") or self._game_target)
        if not ok:
            self.lbl_status.setText("没开摆：%s" % why)
            self._notify("没开摆", why)
            log("macro play aborted (focus): %s" % why)
            return
        # 置前成功才武装全工具的注入闸门：之后每一击发出前都会再核一次前台
        # （回放线程自己还有每轮守卫，这是同一件事的第二道，2026-12-14）。
        game_focus.arm(macro.get("target") or self._game_target)
        self._last_name = name
        self._focus_name = name
        self.lbl_status.setText(head + (f" · {note}" if note else ""))
        if note:
            log("macro play relocate note: %s" % note)
        self._notify(
            "开始摆 " + name,
            ("无限循环，摆到摊位列满自动停（按 %s 可中止）" % stop_key)
            + ("（" + note + "）" if note else ""),
        )
        # 前置提示：前台程序权限更高时，点击注入会被 Windows 静默丢弃
        blocked, reason = self._input_blocked()
        if blocked:
            self._notify("可能无效 · 权限不足", reason)
            log("macro play blocked-by-uipi: %s" % reason)
        # 摊位摆满检测固定生效（界面上已没有开关）：每趟都起轮询，一次图都不省。
        self._start_stall_watch(macro)
        # 页签守卫（docs/需求-摆符页签守卫.md）：每轮开头认一次底栏停在哪个页签，
        # 跑到「召唤灵 / 外观」先点回「道具」再接着摆。前台句柄一并交给回放线程，
        # 每轮点击前再核一次「前台还是不是游戏」（用户中途切窗口也不会点错）。
        guards = self._build_guards(macro, hwnd)
        # QThread 铁律：运行期间保持强引用，结束后再释放
        # 上一轮线程可能还在收尾（UI 已解锁但 run() 尚未 return）：
        # 直接覆盖 self._player 会让旧对象引用归零 → 析构运行中的 QThread → 崩溃。
        self._dispose_player()
        self._play_name = name
        self._player = MacroPlayer(
            schedule,
            warmup_ms=180,
            loop=loop,
            round_clicks=len(events),
            guards=guards,
        )
        self._player.setObjectName("MacroPlayer")
        self._player.progress.connect(self._on_progress)
        self._player.finished_play.connect(self._on_play_done)
        # 守卫的两条回线：探针（跨线程问「底栏停在哪个页签」）/ 报事（写状态栏）
        self._player.probe_request.connect(self._on_macro_probe)
        self._player.anomaly.connect(self._on_macro_anomaly)
        # 线程生命周期只归 finished 管（run() 已返回、线程已退出），
        # 绝不能用 finished_play 做清理：那个信号在 run() 内部发出，线程还活着。
        self._player.finished.connect(self._on_player_finished)
        self.btn_stop.setEnabled(True)
        self._set_ui_locked(True)
        self._update_preview()
        self._player.start()

    # ------------------------------------------------- 页签守卫（2026-12-09）
    # 需求见 docs/需求-摆符页签守卫.md。用户原话：「点太快导致点到召唤灵页面
    # 就取消摆符动作并且铃声提醒」。根因不是「点太快」，是**上架那一击的落点
    # 与底栏「召唤灵」页签是同一批像素**：弹窗盖在上面时它是「上架」，弹窗没画
    # 出来（或已被上一轮关掉）时同一击就切成召唤灵。
    #
    # 2026-12-09 晚用户明确改口径：不要勾选框、不要响铃、不要警告框 —— 工具自己
    # 判断：跑到别页签就点回「道具」再接着摆，点不回去就停。
    def _build_guards(self, macro: Dict[str, Any],
                      hwnd: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """给回放线程配守卫参数；这一格只有 1 击时返回 None（没有可跑偏的第 2 击）。

        「道具」页签的落点由 `tab_guard.recover_point` 按**当前客户区**算出来，
        不用宏里录的坐标——窗口拖过也能算对。定位不到窗口时守卫照样开（认不出
        页签就不动），只是没有回弹落点。
        """
        events = macro.get("events") or []
        if len(events) < 2:
            return None
        # 窗口优先用「设置」里那一项（用户统一口径）；没设才退回宏里录的指纹
        target = self._game_target or macro.get("target") or None
        self._tab.set_target(target)
        self._stall.set_target(target)
        recover = None
        try:
            rect = self._tab.client_rect()
            recover = tab_guard.recover_point(rect) if rect else None
        except Exception as e:                   # noqa: BLE001
            log("macro guard recover point failed: %s" % e)
        if recover is None:
            log("macro guard: 取不到「道具」页签落点，只做「认出来就停」")
        return {
            "enabled": True,
            "recover": recover,
            "tab_timeout_ms": GUARD_TAB_TIMEOUT_MS,
            "settle_ms": GUARD_SETTLE_MS,
            # 前台守卫：回放线程每轮点击前核一次「前台还是不是这个窗口」，
            # 不是就这一轮不发（0 = 没拿到句柄，守卫不启用）
            "hwnd": int(hwnd or 0),
        }

    def _on_macro_probe(self, seq: int, want: str) -> None:
        """回放线程问「底栏现在选中哪个页签」，这里在**主线程**抓那块小图后回话。

        一次往返 5~15ms（只抓 200×18 一条、不过识别模型），每轮开头一次。
        """
        player = self.sender()
        if not isinstance(player, MacroPlayer):
            player = self._player
        if player is None:
            return
        state = STATE_UNKNOWN
        try:
            if want == "tab":
                state = self._tab.read() or STATE_UNKNOWN
        except Exception as e:                   # noqa: BLE001
            log("macro guard probe failed: %s" % e)
            state = STATE_UNKNOWN
        try:
            player.submit_probe(seq, state)
        except Exception:                        # noqa: BLE001
            pass

    def _on_macro_anomaly(self, code: str, text: str) -> None:
        """守卫报事：**只写状态栏**（用户 2026-12-09：不要响铃、不要警告框）。

        现在只有 code="tab"（跑到别的页签、已点回「道具」，下一轮接着摆）。
        守卫里已经没有「停手」这条回线了（2026-12-13 用户：只有摊位满才许停）。
        """
        log("macro guard: %s %s" % (code, text))
        self.lbl_status.setText(text)

    # ------------------------------------------------------ 倍速 / 预览
    def _round_budget_ms(self) -> float:
        """宏本身的预算 = 「单轮上限」− 每轮固定开销（守卫抓图 / 注入 / 循环）。

        2026-12-14 用户：「5-2 的速度太慢了！！！！压到 100 毫秒以内」。
        界面那个 100ms 约束的是**真实一轮**，但旧实现只拿它约束宏的间隔，页签守卫
        与两次 SendInput 还额外占 6~12ms，于是填 100 实际跑 105~110ms。
        这里先把开销扣掉（`ROUND_OVERHEAD_MS`，15ms），宏压到 85ms，实际才落进 100。
        """
        return max(40.0, float(self.round_target_ms) - ROUND_OVERHEAD_MS)

    def _apply_auto_speed(self, name: str, force: bool = False) -> Optional[int]:
        """按指定格子的宏反算倍速填进只读框，让**整轮播完 ≤ 单轮上限**。

        2026-11-20 改口径：旧约束是「每一下点击 ≈ 60 毫秒」，新约束是「一轮播完
        ≤ 用户填的那个毫秒数」（`round_target_ms`）。2 击和 5 击需要的倍速不同，
        所以每一格各算各的——这正是「4×5 统一设定上限」能成立的原因。

        只在「换了一格」时刷新显示值：同一格重复点不必反复算（结果一样）。
        `force=True` 用于开播前与改上限后，无条件重算。

        返回算出的倍速；无法反算（单次点击 / 时长为 0）返回 None 并保持原值。
        """
        if not name:
            return None
        if not force and name == self._auto_speed_for:
            return None
        macro = self.store.load(name)
        if not macro:
            return None
        events = macro.get("events") or []
        speed = auto_speed_for_round(events, self._round_budget_ms())
        self._auto_speed_for = name
        if speed <= 0:
            log(
                "macro auto speed skipped: %s（%d 次点击，无法反算）"
                % (name, len(events))
            )
            return None
        if self.spin_speed.value() != speed:
            # 屏蔽信号：这里只填值，预览由调用方统一刷新一次，避免重复重算
            self.spin_speed.blockSignals(True)
            self.spin_speed.setValue(speed)
            self.spin_speed.blockSignals(False)
        log(
            "macro auto speed: %s -> %dx（单轮上限 %gms，实际 %.1fms）"
            % (
                name,
                speed,
                self.round_target_ms,
                replay_total_ms(events, speed),
            )
        )
        return speed

    def _save_params(self) -> None:
        """把本页参数交给主窗口落库（不存在回调时静默跳过）。"""
        if self._params_cb is None:
            return
        try:
            self._params_cb(self.params())
        except Exception as e:               # noqa: BLE001
            log("macro params save failed: %s" % e)

    def _on_round_target_changed(self, value: int) -> None:
        """用户改了「单轮上限」：钳值 → 落库 → 20 格全部重算 → 预览重算。

        反复重算 20 格是纯计算（每格几十次浮点），没有 OCR、没有抓图，
        连续拖动也感觉不到；不这么做的话格子上的毫秒数会与实际播放不一致。
        """
        v = _clamp_round_target(value)
        if abs(v - float(value)) > 1e-6:
            self.spin_round.blockSignals(True)
            self.spin_round.setValue(int(round(v)))
            self.spin_round.blockSignals(False)
        self.round_target_ms = v
        self._auto_speed_for = None          # 上限变了，缓存全部失效
        self._save_params()
        name = self._focus_name or self._last_name
        if name:
            self._apply_auto_speed(name, force=True)
        self.refresh_slots()
        self._update_preview()
        log("macro round target: %g ms（20 格按各自点击数重算倍速）" % v)

    def _update_preview(self) -> None:
        """预览：这一格原始多久 → 按单轮上限加速后一轮多久。"""
        name = self._focus_name or self._last_name
        macro = self.store.load(name) if name else None
        if not macro or not macro.get("events"):
            self.lbl_preview.setText("选中一格后，这里显示它一轮要多久")
            return
        events = macro["events"]
        speed = auto_speed_for_round(events, self._round_budget_ms())
        effective = float(speed) if speed > 0 else 1.0
        schedule = plan_replay(events, effective, 1)
        round_ms = replay_total_ms(events, effective)
        target = macro.get("target") or {}
        follow = (
            f"跟随窗口位置（{target.get('exe') or '目标窗口'}）"
            if target
            else "无窗口信息，拖动窗口后会错位"
        )
        if speed > 0:
            pace = (f"{speed} 倍，上限 {self.round_target_ms:g} ms"
                    f"（宏 {self._round_budget_ms():g} ms + 每轮开销 "
                    f"{ROUND_OVERHEAD_MS:g} ms）")
            # 物理下限（每击 10ms）压不下来时说实话，别让人以为是算错了
            if round_ms > self.round_target_ms + 0.5:
                pace += "；已到保底下限（%s，压不下去了）" % _fmt_dur(
                    min_round_ms(events)
                )
        else:
            pace = "只有 1 次点击，无需加速"
        round_txt = _fmt_dur(round_ms) if round_ms > 0 else "无间隔"
        stop_key = self.hotkeys_cfg.get("stop", "f11").upper()
        # 无限循环时「本次约多久」没有意义，只说「一轮多久」+ 什么时候会停
        self.lbl_preview.setText(
            f"{name} · 录制于 {_fmt_time(macro.get('created'))} · "
            f"一轮 {len(schedule)} 次点击、{round_txt}（{pace}），"
            f"一直摆到摊位列满（8/8 或 16/16）或按 {stop_key} · {follow}"
        )

    # ------------------------------------------- 摊位摆满以后停止（固定开启）
    def params(self) -> Dict[str, Any]:
        """本页需要落库的参数：只有单轮时长上限。

        摆满停止固定开启、界面没有开关，不再写回 `stop_when_stall_full`。
        """
        return {"round_target_ms": int(round(self.round_target_ms))}

    # ------------------------------------------------- 识别模型（异步，2026-11-11）
    def _request_stall_engine(self) -> str:
        """请求引擎可用，**绝不在主线程等**。返回 "ready" / "loading" / "failed"。

        2026-11-11 用户：「先播放摆符的宏，然后后台启动 OCR 识别，启动识别不要
        阻碍到前台的摆符动作」。所以没加载时只丢一个后台线程出去就返回，
        加载完由 `_on_stall_engine_loaded` 回到主线程接手（起轮询 / 更新提示）。
        """
        if self._stall_engine is not None and self._stall_engine.loaded:
            return "ready"
        if self._stall_loader is not None and self._stall_loader.isRunning():
            return "loading"           # 已经在读了，别开第二个线程
        if self._stall_load_failed:
            return "failed"
        if self._stall_engine is None:
            # 进程外代理：创建本身零成本，真正拉子进程发生在 ensure_loaded（在
            # 下面那个后台线程里），所以这里不会卡住点格子。
            self._stall_engine = RemoteOcrEngine(log=log)
        loader = _StallEngineLoader(self._stall_engine)
        loader.done.connect(self._on_stall_engine_loaded)
        loader.finished.connect(self._on_stall_loader_finished)
        self._stall_loader = loader
        # 文案说实话：本机（火绒 + Defender）首次要 8~19 秒，但那段时间**在子进程里**
        # 烧，界面和摆符点击都不受影响（2026-11-11 晚改，之前同进程加载会整体冻住）。
        self.lbl_stall.setText(
            "识别模型正在独立进程里加载（本机首次约 10~20 秒），"
            "摆符照常进行，模型好了就开始查摊位…"
        )
        log("macro stall ocr loading in worker process")
        # 先把这句话画到屏幕上再起线程：否则用户可能先看到「点了没反应」
        QTimer.singleShot(80, self._kick_stall_loader)
        return "loading"

    def _kick_stall_loader(self) -> None:
        """延迟 80ms 才真正起加载线程（给标签一点时间画出去）。"""
        loader = self._stall_loader
        if loader is not None and not loader.isRunning():
            loader.start()

    def _on_stall_engine_loaded(self, ok: bool, err: str = "") -> None:
        """后台加载结束（主线程槽）。成功就把轮询接上，失败就如实说清楚。"""
        if not ok:
            self._stall_load_failed = True
            # 失败时把子进程收掉，别留个半死的进程在后台（下次点格子会重开）
            if self._stall_engine is not None:
                try:
                    self._stall_engine.close()
                except Exception:            # noqa: BLE001
                    pass
            self._stall_engine = None
            self.lbl_stall.setText("识别模型加载失败，摆满不会自动停")
            log("macro stall ocr load failed: %s" % err)
            self._notify("摆满停止未生效", "识别模型加载失败：%s" % err)
            return
        self._stall_load_failed = False
        log("macro stall ocr loaded")
        if self._stall_target_ready:
            # 模型好了，而这一趟还在摆：从这里才开始查摊位（之前摆满也没关系，
            # 用户 22:29 明确容忍「摆满了以后一直循环，等模型准备好再判」）。
            self.lbl_stall.setText("识别模型已就绪，开始检查摊位计数…")
            self._stall_timer.start()
        else:
            self.lbl_stall.setText("识别模型已就绪，点格子后会持续查摊位计数")

    def _on_stall_loader_finished(self) -> None:
        """线程真的退出了才放手（run() 已返回，析构安全）。"""
        loader = self._stall_loader
        self._stall_loader = None
        if loader is not None:
            loader.deleteLater()

    def _start_stall_watch(self, macro: Dict[str, Any]) -> None:
        """开始回放前调用：设目标窗口、预热模型、起轮询。

        **定位靠宏里录下的窗口指纹**（`macro["target"]`）：v1.4 之前录的老宏没有
        这个字段，此时明确提示「摆满停止不会生效」，绝不静默失效。
        """
        self._stall_full_hit = False
        self._play_stop_note = ""
        # 摊位数守卫复位：起播这一帧先只记基线，不判「掉数」
        self._stall_used_prev = None
        self._stall_up_at = time.monotonic()
        self._stall_warn_at = 0.0
        self._stall_last_note = ""
        self._stall_drop_note = ""
        self._stall_timer.stop()
        self._stall_target_ready = False
        # 轮询间隔跟着「一轮多久」走（2026-11-20）：一轮从 240ms 压到 120ms 之后，
        # 固定的 120ms 就等于「两轮才查一次」——满摊后还会多点一轮，游戏弹
        # 「摊位已满」提示框，后面的点击就落到提示框上了。
        # 下限 80ms：再快主线程被 OCR 吃掉的比例就上去了（单次识别 10~20ms）。
        events = macro.get("events") or []
        speed = auto_speed_for_round(events, self._round_budget_ms())
        round_ms = replay_total_ms(events, speed) if speed > 0 else 0.0
        interval = int(max(80, min(250, round_ms or stall_watch.POLL_INTERVAL_MS)))
        self._stall_timer.setInterval(interval)
        log("macro stall poll: %dms（一轮 %s）" % (interval, _fmt_dur(round_ms)))
        target = macro.get("target") or None
        self._stall.set_target(target)
        if not target:
            self.lbl_stall.setText("该动作没有窗口信息，无法识别摊位计数")
            self._notify(
                "摆满停止未生效",
                "这一格录制时没有记下目标窗口，无法定位「我的摊位 N/M」。"
                "请重新录一次这一格。",
            )
            log("macro stop-when-full skipped: macro has no target")
            return
        self._stall_target_ready = True
        state = self._request_stall_engine()
        if state == "ready":
            self.lbl_stall.setText("正在识别摊位计数…")
            self._stall_timer.start()
        elif state == "loading":
            # 关键：**不等**模型。宏照常开摆，模型读好由 _on_stall_engine_loaded
            # 起轮询（用户 22:29：这期间就算已经摆满也没关系）。
            # 2026-11-11 晚：加载改到独立进程，界面与摆符点击完全不受影响，
            # 所以文案从「会卡一下」改成如实说明「在后台加载、摆符照常」。
            self.lbl_stall.setText(
                "识别模型在独立进程里加载中…先照常摆，模型好了就查摊位"
            )
        else:
            self.lbl_stall.setText("识别模型不可用，摆满不会自动停")
            self._notify(
                "摆满停止未生效",
                "识别模型加载失败，本次回放不会自动停止。",
            )

    def _poll_stall(self) -> None:
        """回放期间的轮询体：读一次计数 → 刷新标签 → 满了就停。

        抓图在主线程做（`QScreen.grabWindow` 非线程安全，与价格 OCR 同一条规矩），
        识别在 OCR 子进程里做（主线程只等几毫秒的管道回包）。点击注入在回放线程里，
        三者互不阻塞。
        """
        if not self._is_playing():
            self._stall_timer.stop()
            return
        if self._stall_engine is None or not self._stall_engine.loaded:
            # 防御：模型还没就绪就停表，别拿半加载的引擎去读
            self._stall_timer.stop()
            return
        read = self._stall.read(self._stall_engine)
        # ★ 先过「摊位数只许涨」守卫：掉数只报警、不停手（见 _guard_stall_count）
        if self._guard_stall_count(read):
            return
        if read.reason == stall_watch.REASON_OK and read.count:
            txt = "识别：%d/%d%s" % (read.count[0], read.count[1],
                                    "（已满）" if read.full else "")
            self.lbl_stall.setText(txt)
        elif read.reason:
            self.lbl_stall.setText("识别：%s" % read.label())
        # 读到 N == M 就停，**没有宽限**：面板计数是打开界面那一刻的快照，别人买走
        # 不会实时减；那点差额由用户自己手动再摆（2026-12-13 用户：「后续有人买走了，
        # 我自己手动再摆，工具无需关注这点了」）。
        if read.full and not self._stall_full_hit:
            self._on_stall_full(read)

    # ---------------------------- 摊位数「只许涨」守卫（2026-12-12 21:5x 事故）
    # 事故：用户在 21:51 点「5-3」开摆，31 秒里一直在点（95ms/轮 ≈ 300 轮），
    # 摊位从头到尾没有摆满（日志里没有 stop-when-full），而**已经上架的临时符被下架了**。
    #
    # 能确定的两件事：
    #   ① 只要一直在正常上架，最多 8 轮（约 1 秒）就该 8/8 触发摆满停止 —— 没触发，
    #      说明这些点击**根本没在「上架」**；
    #   ② 同一时刻日志里有 `macro guard: 认不出当前页签，按原节奏照点` ——
    #      页签认不出来时守卫是**闭着眼睛照点**的（2026-12-09 用户定的口径）。
    # 结论：这一套点击是「坐标固定、不看页面」的，游戏一旦停在「我的摊位」（或者任何
    # 第 2 击落点正好是「下架」+确认框的界面），就会连着把已上架的临时符一个个下掉。
    #
    # 为什么「掉数」这条判据可靠：`我的摊位 N/M` 是打开界面那一刻的快照，
    # **别人买走不会实时减**（2026-12-10 用户实测校正），所以播放期间看到 N 变小，
    # 只可能是「下架」事件 —— 不是误报。工具按 2026-12-13 口径只报警不停手。
    def _guard_stall_count(self, read) -> bool:
        """播放期间摊位数只许涨：掉数**只报警、不停手**（2026-12-13 新口径）。

        返回 True 的语义保留（调用方据此收手），但现在永远返回 False —— 唯一的
        自动停止只剩「摊位摆满」（见 `_on_stall_full`），紧急刹车只有 F11。
        """
        if read.reason != stall_watch.REASON_OK or not read.count:
            return False
        used, total = int(read.count[0]), int(read.count[1])
        prev = self._stall_used_prev
        self._stall_used_prev = used
        if prev is None:
            # 起播第一帧只是基线；顺手把「多久没涨」的计时从**读到数这一刻**开始算
            # （模型加载要 1 秒多，从开播算会白白吃掉宽限）
            self._stall_up_at = time.monotonic()
            log("macro stall base: %d/%d（起播快照）" % (used, total))
            return False
        if used > prev:
            self._stall_up_at = time.monotonic()
            if self._stall_last_note != "%d/%d" % (used, total):
                self._stall_last_note = "%d/%d" % (used, total)
                log("macro stall up: %d -> %d（%d/%d）" % (prev, used, used, total))
            return False
        if used < prev:
            # ★ 2026-12-13 22:4x 用户定死口径：「只有 8/8 和 16/16 才允许停止播放摆符
            #   动作！！！！其他的都不停！！！！！！！紧急刹车只有 F11！！！」
            #   → 掉数**不停手**，只报警（日志 + 状态栏）。工具也不再认那颗按钮写的是
            #   「上架」还是「下架」（2026-12-13 用户：「不需要工具认识这个按钮」）。
            key = "%d->%d" % (prev, used)
            if self._stall_drop_note != key:
                self._stall_drop_note = key
                log("macro stall DROP: %d -> %d（疑似点到「下架」，按新口径不停手，"
                    "要停请按 F11）" % (prev, used))
                self.lbl_status.setText(
                    "⚠ 摊位数 %d → %d（疑似点到下架），仍在继续，按 F11 可停"
                    % (prev, used))
            return False
        # 没涨也没掉：只写一句日志提醒，**不停手**（原因见 STALL_NO_UPGRADE_WARN_S）
        now = time.monotonic()
        if self._stall_up_at and \
                now - self._stall_up_at > STALL_NO_UPGRADE_WARN_S and \
                now - self._stall_warn_at > STALL_NO_UPGRADE_WARN_S:
            self._stall_warn_at = now
            log("macro stall slow: %d/%d 已 %.0f 秒没涨（继续摆）"
                % (used, total, now - self._stall_up_at))
        return False

    def _on_stall_full(self, read) -> None:
        """判定摊位已摆满 → 立即停止回放（用户 2026-11-10 选定「立即停止」）。"""
        self._stall_full_hit = True
        used, total = read.count
        self._play_stop_note = "摊位已摆满（%d/%d），已停止回放" % (used, total)
        self.lbl_stall.setText("识别：%d/%d（已满）" % (used, total))
        self.lbl_status.setText(self._play_stop_note)
        log("macro stop-when-full: %d/%d where=%s text=%r score=%.3f"
            % (used, total, read.where, read.text, read.score))
        self._stall_timer.stop()
        p = self._player
        if p is not None:
            p.stop_play()

    # ------------------------------------------------------------ 播放收尾
    def _set_ui_locked(self, locked: bool) -> None:
        """播放中锁界面：格子、单轮上限、倍速都不许动。

        跑起来以后不许再点格子 / 改参数，否则两套点击会互相踩。
        """
        # 单轮上限是「立刻生效」的参数：播放中改会让这一趟一半快一半慢，
        # 所以跟倍速一起锁住（改完再点格子）。
        self.spin_round.setEnabled(not locked)
        self.spin_speed.setEnabled(not locked)
        if locked:
            for btn in self.btns.values():
                btn.setEnabled(False)
        else:
            self.refresh_slots()

    def _on_progress(self, done: int, total: int) -> None:
        name = self._play_name or ""
        stop_key = self.hotkeys_cfg.get("stop", "f11").upper()
        if total > 0:
            self.lbl_status.setText(f"正在摆「{name}」… {done}/{total}")
        else:
            # total==0 是无限循环的约定：总数未知，摆到满 / F11 为止
            self.lbl_status.setText(
                f"正在摆「{name}」… 已摆 {done} 次"
                f"（摊位列满会自动停，按 {stop_key} 也可停）"
            )

    def _on_play_done(self, complete: bool, failures: int = 0) -> None:
        self.btn_stop.setEnabled(False)
        self._set_ui_locked(False)
        self._stall_timer.stop()
        # 这一趟结束了：摘掉全工具的注入闸门（闸门只服务于正在跑的点击）
        game_focus.disarm()
        self._stall_target_ready = False    # 这一趟结束了，后台加载完别再起轮询
        note = self._play_stop_note
        self._play_stop_note = ""
        name = self._play_name or ""
        # **这里绝对不能清 self._player**：本槽连的是 finished_play，
        # 它在 run() 内部发出，线程此刻还没退出；清引用会析构运行中的
        # QThread → qFatal → 0xc0000409（已实际踩过）。清理只由
        # _on_player_finished（QThread.finished）负责。
        self._refresh_perm_hint()
        if failures:
            blocked, reason = self._input_blocked()
            msg = (
                f"有 {failures} 次点击注入被系统拒绝。"
                + (reason if blocked else
                   "通常是目标程序权限更高，请让本工具以管理员身份运行后再试。")
            )
            self.lbl_status.setText("没点进去：点击注入被系统拒绝")
            self._notify("没点进去", msg)
            log("macro play failures=%d%s" % (failures, (" " + reason) if reason else ""))
            return
        if note:
            # 自动停止只剩「摊位已摆满」一种：文案已经写好，这里不要覆盖成泛泛的
            # 「已停止」，否则用户看不出为什么停了。
            self.lbl_status.setText(note)
            self._notify("摆临时符", note)
            return
        self.lbl_status.setText(
            ("已摆完「%s」" % name) if complete else ("已停止「%s」" % name)
        )
        self._notify(
            "摆临时符",
            ("已摆完「%s」" % name) if complete else ("已停止「%s」" % name),
        )

    def stop_play(self) -> None:
        # F11 / 「停止」：手动摆宏与全自动共用这一个刹车（2026-12-10）
        if self._is_playing():
            self._stall_timer.stop()
            self._player.stop_play()
            self.lbl_status.setText("正在停止…")

    # ------------------------------------------------------------ 收尾
    def leave_page(self) -> str:
        """离开本页时调用：把正在录制 / 正在回放的动作收尾。

        为什么必须做（2026-10-30）：热键改成「按页分发」后，离开本页
        `Ctrl+R` / `F11` 就不再响应；若让动作继续跑，用户既结束不了录制，
        也停不下回放。录制走正常结束流程（保存已录内容，不丢数据），回放直接停。
        返回给用户看的说明文案，空串表示没有动作在跑。
        """
        if self.recorder.running:
            self._finish_record()
            return "已结束录制并保存"
        if self._is_playing():
            self.stop_play()
            return "已停止回放"
        return ""

    def shutdown(self) -> None:
        """退出前调用：停止录制/回放并注销热键。"""
        self._probe_retry_timer.stop()
        if self.recorder.running:
            self.recorder.stop()
        self._stall_timer.stop()
        # OCR 加载线程：QThread 在跑时被析构 → qFatal 崩溃，必须等它结束再放手。
        # 但**不能干等**（模型可能在子进程里还要读 20 秒）：先把子进程掐掉，
        # 管道一断，等回包的那个线程立刻抛错返回（2026-11-11 改进程外后新增）。
        loader = self._stall_loader
        if loader is not None and loader.isRunning():
            log("macro shutdown: killing stall ocr worker to unblock loader")
            if self._stall_engine is not None:
                try:
                    self._stall_engine.kill_now()
                except Exception:            # noqa: BLE001
                    pass
            loader.wait(3000)
        if self._stall_engine is not None:
            try:
                self._stall_engine.close()
            except Exception:                # noqa: BLE001
                pass
            self._stall_engine = None
        # 退出时同样必须等线程结束再释放，否则解释器收尾阶段析构
        # 运行中的 QThread 一样会 abort（关窗就崩）。
        self._dispose_player()
        hk = getattr(self, "_hotkeys", None)
        if hk is not None:
            hk.stop()
