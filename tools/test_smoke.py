# -*- coding: utf-8 -*-
"""摆符助手独立版回归：核心纯函数 + 页面/窗口接线（离屏，不碰真实桌面）。"""
import inspect
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import macro as macro_mod  # noqa: E402
import macro_page as mp_global  # noqa: E402

# 离屏回归里没有真游戏窗口：开摆前切前台放行，避免枚举窗口 + 真睡
mp_global.focus_play_window = lambda target: (True, "", 12345)

import settings as settings_mod  # noqa: E402
import ui_theme  # noqa: E402
from macro import (  # noqa: E402
    MacroStore,
    auto_speed_for_round,
    grid_names,
    parse_position,
    position_name,
    replay_total_ms,
)
from main_window import MainWindow  # noqa: E402
from macro_page import MacroPage  # noqa: E402
from settings_dialog import SettingsDialog  # noqa: E402

_ok = 0
_total = 0


def chk(name, actual, expect):
    global _ok, _total
    _total += 1
    passed = actual == expect
    _ok += passed
    print(f"[{'OK ' if passed else 'FAIL'}] {name}: {actual!r}"
          + ("" if passed else f"  (期望 {expect!r})"))


app = QApplication.instance() or QApplication(sys.argv)

print("\n== 画面区几何（16:9 / 4:3；带/不带标签栏）==")
import auto_region  # noqa: E402
import charm_auto  # noqa: E402
import lister_geom  # noqa: E402
import macro as _macro_mod  # noqa: E402
import scene_geom  # noqa: E402
import tab_guard  # noqa: E402

_s_tab = scene_geom.detect_scene((0, 0, 1920, 1136))
_s_notab = scene_geom.detect_scene((0, 0, 1920, 1080))
_s_43 = scene_geom.detect_scene((0, 0, 1595, 1196))
_s_43tab = scene_geom.detect_scene((0, 0, 1536, 1209))
_s_916 = scene_geom.detect_scene((0, 0, 720, 1280))
chk("16:9 带标签栏 → tab=56 / 画面 1080", (_s_tab.mode, _s_tab.tab_px, _s_tab.height), ("16:9", 56, 1080))
chk("16:9 不带标签栏 → tab=0 / 画面 1080", (_s_notab.mode, _s_notab.tab_px, _s_notab.height), ("16:9", 0, 1080))
chk("16:9 两种形态都支持", (scene_geom.supports_lister(_s_tab), scene_geom.supports_lister(_s_notab)), (True, True))
chk("4:3 裸窗识别成 4:3 且支持", (_s_43.mode, _s_43.tab_px, scene_geom.supports_lister(_s_43)), ("4:3", 0, True))
chk("4:3 带标签栏识别成 4:3/tab57", (_s_43tab.mode, _s_43tab.tab_px, scene_geom.supports_lister(_s_43tab)), ("4:3", 57, True))
chk("9:16 仍不支持", (_s_916.mode, scene_geom.supports_lister(_s_916)), ("9:16", False))
chk("侧边聊天面板（16:9 锚左 + 面板）", scene_geom.detect_scene((0, 0, 2525, 1124)).panel, True)

_grid = charm_auto.grid_region()
chk("16:9 标签栏 1920×1136：原坐标逐像素不变",
    auto_region.from_ratio(_grid, (0, 0, 1920, 1136)), (1072, 355, 1462, 841))
chk("16:9 非标签栏 1920×1080：上移 56px",
    auto_region.from_ratio(_grid, (0, 0, 1920, 1080)), (1072, 299, 1462, 785))
chk("16:9 标签栏 1959×1159：等比到画面区",
    auto_region.from_ratio(_grid, (0, 0, 1959, 1159)), (1094, 362, 1492, 858))
chk("4:3 摆摊格框（1536×1209 实拍标定）",
    auto_region.from_ratio(_grid, (0, 0, 1536, 1209)), (913, 347, 1393, 947))
chk("4:3 裸窗 1595×1196 按画面区缩放",
    auto_region.from_ratio(_grid, (0, 0, 1595, 1196)), (948, 301, 1447, 924))

_stall = auto_region.stall_count_region()
chk("摊位计数框 标签栏基线不变",
    auto_region.from_ratio(_stall, (0, 0, 1920, 1136)), (450, 360, 640, 408))
chk("摊位计数框 非标签栏上移 56px",
    auto_region.from_ratio(_stall, (0, 0, 1920, 1080)), (450, 304, 640, 352))
chk("4:3 摊位计数框（面板标题）",
    auto_region.from_ratio(_stall, (0, 0, 1536, 1209)), (130, 335, 330, 385))
chk("4:3 摊位计数框（上架弹窗徽标）",
    auto_region.from_ratio(auto_region.stall_count_dialog_region(), (0, 0, 1536, 1209)),
    (210, 178, 450, 248))

chk("页签落点 16:9 标签栏不变", tab_guard.point_of("道具", (0, 0, 1920, 1136)), (1135, 897))
chk("页签落点 16:9 非标签栏上移", tab_guard.point_of("道具", (0, 0, 1920, 1080)), (1135, 841))
chk("页签取样块 16:9 标签栏不变", tab_guard.swatch_of("道具", (0, 0, 1920, 1136)), (1120, 865, 1151, 883))
chk("页签取样块 非标签栏上移 56", tab_guard.swatch_of("道具", (0, 0, 1920, 1080)), (1120, 809, 1151, 827))
chk("4:3 页签落点 道具/召唤灵/外观",
    (tab_guard.point_of("道具", (0, 0, 1536, 1209)),
     tab_guard.point_of("召唤灵", (0, 0, 1536, 1209)),
     tab_guard.point_of("外观", (0, 0, 1536, 1209))),
    ((987, 1006), (1152, 1006), (1317, 1006)))
chk("4:3 页签取样块（纯填充处）",
    tab_guard.swatch_of("道具", (0, 0, 1536, 1209)), (975, 976, 999, 992))
chk("4:3 裸窗页签落点按画面区缩放",
    tab_guard.point_of("道具", (0, 0, 1595, 1196)), (1025, 985))

_ev = [{"t": 0, "button": "left", "rx": 300, "ry": 400, "x": 0, "y": 0}]
_out, _sc = _macro_mod.relocate_events(_ev, (100, 100, 2020, 1236), (100, 100, 2020, 1180))
chk("宏 标签栏→非标签栏：y 上移 56", (_out[0]["x"], _out[0]["y"], _sc), (400, 444, False))
_ev_nt = [{"t": 0, "button": "left", "rx": 300, "ry": 344, "x": 0, "y": 0}]
_out2, _sc2 = _macro_mod.relocate_events(_ev_nt, (100, 100, 2020, 1180), (200, 200, 2120, 1336))
chk("宏 非标签栏→标签栏：y 下移 56 并平移", (_out2[0]["x"], _out2[0]["y"], _sc2), (500, 600, False))
_out3, _sc3 = _macro_mod.relocate_events(_ev, (0, 0, 1920, 1136), (0, 0, 1280, 720))
chk("宏 换分辨率：按画面区等比缩放", (_out3[0]["x"], _out3[0]["y"], _sc3), (200, 229, True))
_out4, _sc4 = _macro_mod.relocate_events(_ev, (0, 0, 1920, 1136), (50, 60, 1970, 1196))
chk("宏 同尺寸只平移（原坐标精度不变）", (_out4[0]["x"], _out4[0]["y"], _sc4), (350, 460, False))
_ev43 = [{"t": 0, "button": "left", "rx": 987, "ry": 407, "x": 0, "y": 0}]
_out5, _sc5 = _macro_mod.relocate_events(_ev43, (0, 0, 1536, 1209), (0, 0, 1536, 1209))
chk("宏 4:3 同尺寸原样", (_out5[0]["x"], _out5[0]["y"], _sc5), (987, 407, False))
_out6, _sc6 = _macro_mod.relocate_events(_ev43, (0, 0, 1536, 1209), (0, 0, 1595, 1252))
chk("宏 4:3 换尺寸按画面区缩放", (_out6[0]["x"], _out6[0]["y"], _sc6), (1025, 419, True))
chk("4:3 格中心 (1-1)/(5-4)",
    (lister_geom.slot_center("4:3", 1, 1), lister_geom.slot_center("4:3", 5, 4)),
    ((973.0, 350.0), (1333.0, 830.0)))

_orig_find = _macro_mod.find_target_window
try:
    _t169 = {"exe": "mytabctrl_x64r.exe", "cls": "c", "title": "t",
             "client": [598, 0, 2557, 1159]}
    _evs169 = [
        {"t": 805, "button": "left", "rx": 1146, "ry": 427, "x": 0, "y": 0},
        {"t": 1787, "button": "left", "rx": 1315, "ry": 880, "x": 0, "y": 0},
    ]
    _macro_mod.find_target_window = lambda t: {"hwnd": 1, "client": (0, 0, 1536, 1209)}
    _ce, _cnote = _macro_mod.resolve_events_for_replay(_evs169, _t169, slot_name="1-1")
    chk("跨比例 16:9 宏 → 4:3：格中心 + 上架按钮",
        [(e["x"], e["y"]) for e in _ce], [(973, 407), (1180, 982)])
    chk("跨比例换算保留原时间间隔", [e["t"] for e in _ce], [805, 1787])
    chk("跨比例换算有提示", "4:3" in _cnote, True)
    _raised = False
    try:
        _macro_mod.resolve_events_for_replay(_evs169, _t169, slot_name="非标准名")
    except _macro_mod.CrossModeError:
        _raised = True
    chk("跨比例 + 非标准两击宏 → 拒绝（CrossModeError）", _raised, True)
    _t43 = {"exe": "mytabctrl_x64r.exe", "cls": "c", "title": "t",
            "client": [0, 0, 1536, 1209]}
    _evs43 = [
        {"t": 500, "button": "left", "rx": 973, "ry": 407, "x": 0, "y": 0},
        {"t": 1500, "button": "left", "rx": 1180, "ry": 982, "x": 0, "y": 0},
    ]
    _macro_mod.find_target_window = lambda t: {"hwnd": 1, "client": (0, 0, 1920, 1136)}
    _ce2, _ = _macro_mod.resolve_events_for_replay(_evs43, _t43, slot_name="4-4")
    chk("跨比例 4:3 宏 → 16:9：格中心 + 上架按钮",
        [(e["x"], e["y"]) for e in _ce2], [(1411, 694), (1288, 873)])
    _macro_mod.find_target_window = lambda t: {"hwnd": 1, "client": (0, 0, 1536, 1209)}
    _ce3, _n3 = _macro_mod.resolve_events_for_replay(_evs43, _t43, slot_name="4-4")
    chk("同比例 4:3 回放原样（精确到像素）",
        [(e["x"], e["y"]) for e in _ce3], [(973, 407), (1180, 982)])
finally:
    _macro_mod.find_target_window = _orig_find

_orig_resolve = mp_global.game_focus.resolve_hwnd
_orig_rect = mp_global.client_rect_screen
try:
    mp_global.game_focus.resolve_hwnd = lambda target=None: 123
    mp_global.client_rect_screen = lambda hwnd: (0, 0, 1536, 1209)
    chk("4:3 带标签栏窗口：允许", mp_global.lister_scene_problem(None), "")
    mp_global.client_rect_screen = lambda hwnd: (0, 0, 1595, 1196)
    chk("4:3 裸窗窗口：允许", mp_global.lister_scene_problem(None), "")
    mp_global.client_rect_screen = lambda hwnd: (0, 0, 1920, 1080)
    chk("16:9 非标签栏窗口：允许", mp_global.lister_scene_problem(None), "")
    mp_global.client_rect_screen = lambda hwnd: (0, 0, 1920, 1136)
    chk("16:9 标签栏窗口：允许", mp_global.lister_scene_problem(None), "")
    mp_global.client_rect_screen = lambda hwnd: (0, 0, 720, 1280)
    chk("9:16 窗口：给出拒绝说明", "9:16" in mp_global.lister_scene_problem(None), True)
    mp_global.game_focus.resolve_hwnd = lambda target=None: 0
    chk("找不到窗口：交给原流程不拦", mp_global.lister_scene_problem(None), "")
finally:
    mp_global.game_focus.resolve_hwnd = _orig_resolve
    mp_global.client_rect_screen = _orig_rect

print("\n== 配置默认值 ==")
cfg = settings_mod.DEFAULT_CONFIG
chk("录制热键", cfg.get("macro_hotkey_record"), "ctrl+r")
chk("播放热键", cfg.get("macro_hotkey_play"), "ctrl+p")
chk("停止热键", cfg.get("macro_hotkey_stop"), "f11")
chk("单轮上限默认", cfg.get("macro_round_target_ms"), 120)
chk("默认请求管理员", cfg.get("request_admin"), True)
chk("f10→f11 迁移登记", settings_mod.MIGRATIONS.get("macro_stop_f10_to_f11"),
    ("macro_hotkey_stop", "f10", "f11"))

print("\n== 盘面命名 ==")
chk("4-4 → (4,4)", parse_position("4-4"), (4, 4))
chk("序号最大 5-4", parse_position("5-4"), (5, 4))
chk("越界不认", parse_position("6-1"), None)
chk("历史副本不认", parse_position("4-4 (2)"), None)
chk("20 个格子齐全", len(grid_names()), 20)
chk("首格 1-1 末格 5-4", (grid_names()[0], grid_names()[-1]), ("1-1", "5-4"))
chk("双向换算", position_name(*parse_position("3-2")), "3-2")

print("\n== 单轮上限反算 ==")
_two = [{"t": 0, "x": 1, "y": 1}, {"t": 1460, "x": 2, "y": 2}]
chk("2击1.46s 上限120 → 13倍", auto_speed_for_round(_two, 120), 13)
chk("实际落进上限", replay_total_ms(_two, 13) <= 120.0, True)
chk("单次点击无法反算", auto_speed_for_round([{"t": 0}], 120), 0)

print("\n== 宏存储 ==")
with tempfile.TemporaryDirectory() as td:
    store = MacroStore(Path(td))
    name = store.save({"name": "4-4", "events": _two}, overwrite=True)
    chk("保存返回原名", name, "4-4")
    chk("覆盖保存不生成副本", store.save({"name": "4-4", "events": _two}, overwrite=True), "4-4")
    chk("读回事件", len(store.load("4-4")["events"]), 2)
    chk("删除成功", store.delete("4-4"), True)

print("\n== 主题 ==")
chk("三套主题", sorted(ui_theme.theme_names()), ["azure", "dark", "light"])
chk("未知主题归一到 light", ui_theme.normalize_theme("nope"), "light")
for m in ("light", "dark", "azure"):
    chk("主题 %s 生成 QSS" % m, "QPushButton#slotBtn" in ui_theme.qss(m), True)

print("\n== 主窗口 / 页面接线 ==")
with tempfile.TemporaryDirectory() as td:
    win = MainWindow(theme="dark")
    mp = MacroPage(MacroStore(Path(td)), {"record": "ctrl+r", "play": "ctrl+p", "stop": "f11"})
    win.set_page(mp)
    win.show()
    chk("窗口标题", win.windowTitle(), "摆符助手")
    chk("20 个位置格", len(mp.btns), 20)
    chk("空格子第二行是 +", mp.btns["4-4"].text(), "4-4\n+")
    chk("停止按钮初始禁用", mp.btn_stop.isEnabled(), False)
    chk("倍速框只读", mp.spin_speed.isReadOnly(), True)
    # 保存一个已录格：点一下走播放（这里替换 play_slot 避免真起 QThread）
    mp.store.save({"name": "4-4", "created": "2026-12-17T12:00:00",
                   "events": [dict(e) for e in _two]}, overwrite=True)
    mp.refresh_slots()
    chk("已录格显示次数与毫秒", mp.btns["4-4"].text().startswith("4-4\n2 次 · "), True)
    played = []
    mp.play_slot = lambda n: played.append(n)
    mp._on_slot_clicked("4-4")
    chk("点已录格 = 摆这一格", played, ["4-4"])
    # 高亮属性
    mp._set_hint_cell("4-4")
    chk("高亮格挂 hint", mp.btns["4-4"].property("hint"), True)
    chk("其他格不亮", bool(mp.btns["4-3"].property("hint")), False)
    mp._clear_hint()
    # 单轮上限改动的落库回调
    got = {}
    mp._params_cb = lambda p: got.update(p)
    mp.spin_round.setValue(100)
    chk("改单轮上限落库", got.get("round_target_ms"), 100)
    mp.shutdown()
    win._force_close = True
    win.close()

print("\n== 设置对话框 ==")
with tempfile.TemporaryDirectory() as td:
    cfg2 = dict(settings_mod.DEFAULT_CONFIG)
    dlg = SettingsDialog(cfg2)
    dlg.combo_theme.setCurrentIndex(dlg.combo_theme.findData("azure"))
    dlg.combo_close.setCurrentIndex(dlg.combo_close.findData("tray"))
    dlg.hk_stop.setKeySequence("f12")
    dlg._on_ok()
    out = dlg.result_config()
    chk("主题写回", out.get("theme"), "azure")
    chk("关闭行为写回", out.get("on_close"), "tray")
    chk("停止热键写回", out.get("macro_hotkey_stop"), "f12")
    chk("游戏窗口默认自动", out.get("game_window"), None)

print("\n== 摆符高亮：聚焦时重新识别（2026-12-21）==")
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402

# 场景守卫与真实桌面解耦：本段只测「聚焦 → 认一次 / 补认」这套逻辑
_orig_scene_problem = mp_global.lister_scene_problem
_orig_scan_grid = charm_auto.scan_grid
mp_global.lister_scene_problem = lambda target: ""

with tempfile.TemporaryDirectory() as td:
    win2 = MainWindow(theme="light")
    mp2 = MacroPage(MacroStore(Path(td)), {"record": "ctrl+r", "play": "ctrl+p",
                                            "stop": "f11"})
    win2.set_page(mp2)
    win2.show()
    chk("高亮机制还在", (hasattr(mp2, "_probe_target"), hasattr(mp2, "_set_hint_cell")),
        (True, True))
    chk("聚焦识别入口 probe_on_focus 在", hasattr(mp2, "probe_on_focus"), True)
    chk("不再有 900ms 周期重扫定时器", hasattr(mp2, "_probe_timer"), False)
    chk("补认是单发定时器 + 有上限",
        (mp2._probe_retry_timer.isSingleShot(), mp_global.PROBE_RETRY_MAX),
        (True, 15))

    # 窗口回到前台 → window_activated 信号
    _act = []
    win2.window_activated.connect(lambda: _act.append(1))
    QCoreApplication.sendEvent(win2, QEvent(QEvent.WindowActivate))
    chk("主窗口回到前台 → window_activated", len(_act), 1)

    # 可见时的聚焦：认一次；同一瞬间连发的重复事件合并
    calls = []
    real_target = mp2._probe_target
    mp2._probe_target = lambda reason="": calls.append(reason)
    mp2.probe_on_focus("show_main")
    mp2.probe_on_focus("activate")
    chk("聚焦时识别一次（重复事件合并）", calls, ["show_main"])
    mp2._probe_last_at = 0.0
    mp2.probe_on_focus("activate")
    chk("隔一会儿再聚焦会重新识别", calls, ["show_main", "activate"])
    mp2._probe_last_at = 0.0
    mp2.set_game_window({"exe": "game.exe", "cls": "c", "title": "t"})
    chk("换游戏窗口也走同一入口", calls[-1], "game_window")
    mp2._probe_target = real_target

    # 窗口暂时拿不到：排单发补认，拿到帧就停
    class _FakeScanner:
        def __init__(self):
            self.frame = None
            self.calls = 0

        def set_target(self, t):
            pass

        def resolve(self):
            return True

        def grab_grid(self):
            self.calls += 1
            return self.frame

    class _FakeScan:
        cells = 1
        charm = 1
        vetoed = 0
        top = 0.9
        scores = {(0, 0): 0.9}
        candidates = [(0, 0)]

        def pick(self):
            return (0, 0)

    fake = _FakeScanner()
    _icon_dir = Path(td) / "icons"
    _icon_dir.mkdir(exist_ok=True)
    mp2._probe_scanner = fake
    mp2._game_target = {"exe": "game.exe", "cls": "c", "title": "t"}
    mp2._book = charm_auto.IconBook(_icon_dir)
    mp2._book.load()
    mp2._probe_last_at = 0.0
    mp2.probe_on_focus("show")
    chk("拿不到画面：先清掉旧高亮", mp2._hint_cell, None)
    chk("拿不到画面：补认定时器已排上", mp2._probe_retry_timer.isActive(), True)
    fake.frame = object()
    charm_auto.scan_grid = lambda frame, book=None, mode="16:9": _FakeScan()
    mp2._probe_retry_tick()
    chk("补认拿到帧：点亮 1-1", mp2._hint_cell, "1-1")
    chk("补认成功：计时器停掉、计数清零",
        (mp2._probe_retry_timer.isActive(), mp2._probe_retries), (False, 0))
    chk("补认真的抓了第二帧", fake.calls, 2)

    # 抓到帧但没认出临时符（空扫描）也不补认 —— 那不是窗口问题
    class _EmptyScan(_FakeScan):
        cells = 0
        charm = 0
        top = 0.0
        scores = {}
        candidates = []

        def pick(self):
            return None

    charm_auto.scan_grid = lambda frame, book=None, mode="16:9": _EmptyScan()
    mp2._probe_last_at = 0.0
    mp2.probe_on_focus("show")
    chk("抓到帧但没符：不排补认",
        (mp2._hint_cell, mp2._probe_retries, mp2._probe_retry_timer.isActive()),
        (None, 0, False))

    # 一直拿不到窗口：补认有上限，不会变成无限周期重扫
    fake.frame = None
    mp2._probe_last_at = 0.0
    mp2.probe_on_focus("show")
    base_calls = fake.calls
    for _ in range(40):
        if not mp2._probe_retry_timer.isActive():
            break
        mp2._probe_retry_timer.stop()   # 模拟单发到点（触发后自己失活）
        mp2._probe_retry_tick()
    chk("补认封顶（不是无限重扫）",
        (mp2._probe_retries, mp2._probe_retry_timer.isActive()),
        (mp_global.PROBE_RETRY_MAX, False))
    chk("封顶补认次数 = PROBE_RETRY_MAX", fake.calls - base_calls,
        mp_global.PROBE_RETRY_MAX)

    # 画面比例不支持（场景守卫）→ 直接说明原因，不补认、不点亮
    mp_global.lister_scene_problem = lambda target: "当前游戏窗口是 9:16 画面：暂不支持"
    mp2._probe_last_at = 0.0
    mp2._probe_retries = 0
    mp2.probe_on_focus("show")
    chk("不支持的画面比例：不点亮、不补认",
        (mp2._hint_cell, mp2._probe_retries, mp2._probe_retry_timer.isActive()),
        (None, 0, False))

    mp2.shutdown()
    win2._force_close = True
    win2.close()

mp_global.lister_scene_problem = _orig_scene_problem
charm_auto.scan_grid = _orig_scan_grid

print("\n== 摆符 4:3 同步（图标抠图 / 扫描模式 / 区域口径）==")
chk("盘面 9:16：拒绝还原（返回 None）",
    auto_region.from_ratio(_grid, (0, 0, 720, 1280)), None)
chk("摊位计数框 9:16：拒绝还原",
    auto_region.from_ratio(_stall, (0, 0, 720, 1280)), None)
chk("老区域（价格框）仍走旧口径、不受 4:3 改动影响",
    auto_region.from_ratio(auto_region.PRICE_FIRST_ITEM, (0, 0, 1920, 1136)),
    (892, 437, 1048, 479))
chk("4:3 页签回弹点就是「道具」",
    tab_guard.recover_point((0, 0, 1536, 1209)),
    tab_guard.point_of("道具", (0, 0, 1536, 1209)))
chk("9:16 页签落点返回 None",
    tab_guard.point_of("道具", (0, 0, 720, 1280)), None)

_orig_resolve2 = mp_global.game_focus.resolve_hwnd
_orig_rect2 = mp_global.client_rect_screen
try:
    mp_global.game_focus.resolve_hwnd = lambda target=None: 123
    mp_global.client_rect_screen = lambda hwnd: (0, 0, 720, 1280)
    _p916 = mp_global.lister_scene_problem(None)
    chk("9:16 竖屏：拒绝并说明 16:9 与 4:3",
        ("9:16" in _p916 and "16:9 与 4:3" in _p916), True)
    mp_global.client_rect_screen = lambda hwnd: None
    chk("取不到窗口：不拦截（交给原流程提示）", mp_global.lister_scene_problem(None), "")
finally:
    mp_global.game_focus.resolve_hwnd = _orig_resolve2
    mp_global.client_rect_screen = _orig_rect2

_cell_img = np.zeros((120, 120, 3), np.uint8)
_cell_img[:75] = (255, 0, 0)
_cell_img[80:] = (0, 255, 0)
_p16 = charm_auto.icon_patch(_cell_img)
_p43 = charm_auto.icon_patch(_cell_img, "4:3")
chk("4:3 图标抠图比例与 16:9 不同（避开下方等级字）",
    bool((_p16 != _p43).any()), True)
chk("scan_grid 支持 mode 参数",
    "mode: str = \"16:9\"" in inspect.getsource(charm_auto.scan_grid), True)
chk("CharmScanner 记录当前比例",
    "self.mode = scene.mode" in inspect.getsource(charm_auto.CharmScanner._grab), True)
_src_page = (ROOT / "src" / "macro_page.py").read_text(encoding="utf-8")
chk("页面扫描传入当前窗口比例",
    "mode=getattr(scanner, \"mode\", \"16:9\")" in _src_page, True)
chk("页面比例守卫提示 16:9 与 4:3",
    "摆符只支持 16:9 与 4:3 画面" in _src_page, True)
chk("页面开摆按格子名跨比例合成", "slot_name=name" in _src_page, True)
chk("页面开摆前有比例守卫",
    "lister_scene_problem(self._game_target or macro.get(\"target\"))" in _src_page, True)

print(f"\n结果：{_ok}/{_total} 通过")
sys.exit(0 if _ok == _total else 1)
