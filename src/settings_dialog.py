"""设置对话框：通用（主题 / 游戏窗口 / 关闭行为 / 权限）与热键两页。"""
from __future__ import annotations

import copy
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from logger import log


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("hint")
    lbl.setWordWrap(True)
    return lbl


class SettingsDialog(QDialog):
    def __init__(self, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置 · 摆符助手")
        self.setMinimumWidth(580)
        self.setObjectName("settingsDialog")
        self._cfg = copy.deepcopy(config)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("settingsTabs")
        root.addWidget(self.tabs, 1)

        # ============================================================ 通用
        tab_gen = QWidget()
        form = QFormLayout(tab_gen)
        form.setLabelAlignment(Qt.AlignRight)
        form.setContentsMargins(12, 14, 12, 14)
        form.setVerticalSpacing(9)
        self.tabs.addTab(tab_gen, "通用")

        self.combo_theme = QComboBox()
        self.combo_theme.addItem("米白（默认）", "light")
        self.combo_theme.addItem("夜晚深色", "dark")
        self.combo_theme.addItem("水彩晴蓝（渐变）", "azure")
        tidx = self.combo_theme.findData(str(self._cfg.get("theme", "light")))
        self.combo_theme.setCurrentIndex(tidx if tidx >= 0 else 0)
        self.combo_theme.setFixedWidth(150)
        form.addRow("界面主题：", self.combo_theme)

        # ---- 游戏窗口（识别高亮 / 开摆置前 / 摊位满识别都按它找窗口）
        self._game_window: Optional[Dict[str, Any]] = (
            dict(self._cfg.get("game_window") or {}) or None
        )
        self.lbl_game_window = QLabel(self._game_window_text())
        self.lbl_game_window.setObjectName("subtitle")
        self.lbl_game_window.setTextInteractionFlags(Qt.TextSelectableByMouse)
        btn_pick_win = QPushButton("选取窗口")
        btn_pick_win.setCursor(Qt.PointingHandCursor)
        btn_pick_win.setToolTip(
            "选游戏窗口：识别该摆哪一格、开摆前切前台、读取「我的摊位 N/M」都按它。\n"
            "存的是 exe + 窗口类指纹，游戏重开 / 拖动 / 改分辨率都能找回来。"
        )
        btn_pick_win.clicked.connect(self._pick_game_window)
        btn_clear_win = QPushButton("自动识别")
        btn_clear_win.setCursor(Qt.PointingHandCursor)
        btn_clear_win.setToolTip("不指定窗口：自动寻找《梦幻西游》游戏客户端。")
        btn_clear_win.clicked.connect(self._clear_game_window)
        win_row = QHBoxLayout()
        win_row.addWidget(self.lbl_game_window, 1)
        win_row.addWidget(btn_pick_win)
        win_row.addWidget(btn_clear_win)
        form.addRow("游戏窗口：", win_row)

        # ---- 关闭主界面
        self.combo_close = QComboBox()
        self.combo_close.addItem("每次询问", "ask")
        self.combo_close.addItem("直接退出工具", "exit")
        self.combo_close.addItem("托底到托盘", "tray")
        cidx = self.combo_close.findData(str(self._cfg.get("on_close", "ask")))
        self.combo_close.setCurrentIndex(cidx if cidx >= 0 else 0)
        self.combo_close.setFixedWidth(150)
        close_row = QHBoxLayout()
        close_row.addWidget(self.combo_close)
        close_row.addWidget(QLabel("点主界面右上角 × 时怎么处理"))
        close_row.addStretch(1)
        form.addRow("关闭主界面：", close_row)

        self.chk_admin = QCheckBox("启动时自动请求管理员权限（修改后下次启动生效）")
        self.chk_admin.setChecked(bool(self._cfg.get("request_admin", True)))
        form.addRow("权限：", self.chk_admin)

        form.addRow("", _hint(
            "游戏客户端以管理员身份运行时，本工具也必须以管理员身份运行，"
            "否则录制收不到游戏里的点击、回放点击也发不进去（Windows UIPI 限制）。"
        ))

        # ============================================================ 热键
        tab_hk = QWidget()
        hform = QFormLayout(tab_hk)
        hform.setLabelAlignment(Qt.AlignRight)
        hform.setContentsMargins(12, 14, 12, 14)
        hform.setVerticalSpacing(9)
        self.tabs.addTab(tab_hk, "热键")

        self.hk_record = QKeySequenceEdit(
            QKeySequence(str(self._cfg.get("macro_hotkey_record", "ctrl+r")))
        )
        self.hk_play = QKeySequenceEdit(
            QKeySequence(str(self._cfg.get("macro_hotkey_play", "ctrl+p")))
        )
        self.hk_stop = QKeySequenceEdit(
            QKeySequence(str(self._cfg.get("macro_hotkey_stop", "f11")))
        )
        for ed in (self.hk_record, self.hk_play, self.hk_stop):
            ed.setMaximumWidth(200)
        hform.addRow("开始 / 结束录制：", self.hk_record)
        hform.addRow("重播上一次：", self.hk_play)
        hform.addRow("紧急停止回放：", self.hk_stop)
        hform.addRow("", _hint(
            "带 Ctrl / Alt / Shift 的组合键走系统注册（不会漏到游戏里）；"
            "裸键（如 F11）走键盘监听、不吞键。修改热键后需要重启本软件生效。"
        ))

        # ============================================================ 按钮
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("保存")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    # ------------------------------------------------------------------ 游戏窗口
    def _game_window_text(self) -> str:
        t = self._game_window or {}
        if not t:
            return "自动识别游戏窗口"
        title = str(t.get("title") or "")
        exe = str(t.get("exe") or "")
        return (title or exe or "已指定窗口") + (("　·　" + exe) if exe else "")

    def _pick_game_window(self) -> None:
        import window_picker

        try:
            dlg = window_picker.WindowPickerDialog(
                self, self._game_window,
                title="选取游戏窗口",
                hint=("选游戏客户端。识别高亮、开摆前切前台、读取「我的摊位 N/M」"
                      "都按这个窗口来。\n存的是「exe + 窗口类」指纹，"
                      "游戏重开 / 拖动 / 改分辨率都还能找回来。"),
            )
            if dlg.exec() != QDialog.Accepted:
                return
            chosen = dlg.chosen()
            if not chosen:
                return
            self._game_window = dict(chosen)
            self.lbl_game_window.setText(self._game_window_text())
        except Exception as e:  # noqa: BLE001
            log("settings pick game window failed: %s" % e)

    def _clear_game_window(self) -> None:
        self._game_window = None
        self.lbl_game_window.setText(self._game_window_text())

    # ------------------------------------------------------------------ 确认
    @staticmethod
    def _combo_of(edit: QKeySequenceEdit, fallback: str) -> str:
        seq = edit.keySequence().toString().strip()
        if not seq:
            return fallback
        parts = [p.strip().lower() for p in seq.replace(" ", "").split("+") if p.strip()]
        # QKeySequence 的特殊键名（如 F11）保持小写即可；普通字母保持单字符
        out = []
        for p in parts:
            if len(p) == 1:
                out.append(p)
            elif p.startswith("f") and p[1:].isdigit():
                out.append(p)
            else:
                out.append(p)
        return "+".join(out)

    def _on_ok(self) -> None:
        self._cfg["macro_hotkey_record"] = self._combo_of(
            self.hk_record, str(self._cfg.get("macro_hotkey_record", "ctrl+r")))
        self._cfg["macro_hotkey_play"] = self._combo_of(
            self.hk_play, str(self._cfg.get("macro_hotkey_play", "ctrl+p")))
        self._cfg["macro_hotkey_stop"] = self._combo_of(
            self.hk_stop, str(self._cfg.get("macro_hotkey_stop", "f11")))
        self.accept()

    def result_config(self) -> Dict[str, Any]:
        cfg = dict(self._cfg)
        cfg["game_window"] = dict(self._game_window) if self._game_window else None
        cfg["theme"] = str(self.combo_theme.currentData() or "light")
        cfg["on_close"] = str(self.combo_close.currentData() or "ask")
        cfg["request_admin"] = bool(self.chk_admin.isChecked())
        return cfg
