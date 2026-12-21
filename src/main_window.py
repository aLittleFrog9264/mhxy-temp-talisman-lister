"""主窗口：只装「摆临时符」一个功能页。

界面沿用原「开心的工具箱」的摆临时符页（页头卡片 + 4×5 位置盘面 + 回放参数 +
状态栏），另加一条顶栏：左侧软件名，右侧「⚙ 设置」。
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import ui_theme
from tray import APP_NAME, APP_VER


class MainWindow(QMainWindow):
    """应用主窗口（摆临时符）。"""

    # 2026-12-21：主窗口重新回到前台 / 从最小化恢复 → 摆符页重新识别并点亮格子。
    # 最小化再点任务栏恢复不会触发 showEvent，所以必须听窗口级事件。
    window_activated = Signal()

    def __init__(
        self,
        *,
        theme: str = "light",
        on_open_settings: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1020, 780)
        self.setMinimumSize(900, 640)
        self._force_close = False
        self._on_close_request = on_close
        self._page: Optional[QWidget] = None
        self._build_ui(on_open_settings)
        self.apply_theme(theme)

    def event(self, e) -> bool:
        """主窗口回到前台 / 从最小化恢复 → 广播 `window_activated`（2026-12-21）。"""
        res = super().event(e)
        try:
            t = e.type()
            if t == QEvent.WindowActivate:
                self.window_activated.emit()
            elif t == QEvent.WindowStateChange and not self.isMinimized():
                self.window_activated.emit()
        except Exception:                     # noqa: BLE001
            pass
        return res

    # ------------------------------------------------------------------ UI
    def _build_ui(self, on_open_settings) -> None:
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 顶栏：软件名 + 版本 + 设置齿轮
        top = QWidget()
        tlay = QHBoxLayout(top)
        tlay.setContentsMargins(18, 12, 16, 4)
        tlay.setSpacing(8)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        tlay.addWidget(title)
        ver = QLabel(APP_VER)
        ver.setObjectName("hint")
        tlay.addWidget(ver)
        tlay.addStretch(1)

        self.btn_gear = QPushButton("⚙ 设置")
        self.btn_gear.setObjectName("plain")
        self.btn_gear.setCursor(Qt.PointingHandCursor)
        self.btn_gear.setToolTip("界面主题、游戏窗口、热键、关闭行为…")
        if on_open_settings is not None:
            self.btn_gear.clicked.connect(on_open_settings)
        tlay.addWidget(self.btn_gear)
        root.addWidget(top)

        # ---- 功能页宿主（MacroPage 由外部 set_page 塞进来）
        self._host = QWidget()
        self._host_lay = QVBoxLayout(self._host)
        self._host_lay.setContentsMargins(14, 8, 14, 12)
        self._host_lay.setSpacing(8)
        root.addWidget(self._host, 1)

    def set_page(self, widget: QWidget) -> None:
        """把功能页（MacroPage）装进主窗口。"""
        if self._page is not None:
            self._host_lay.removeWidget(self._page)
            self._page.setParent(None)
        self._page = widget
        self._host_lay.addWidget(widget, 1)

    # ------------------------------------------------------------ 主题
    def apply_theme(self, mode: str) -> None:
        self.setStyleSheet(ui_theme.qss(mode))

    # ------------------------------------------------------------ 关闭
    def closeEvent(self, e) -> None:  # noqa: N802 - Qt 约定
        if self._force_close:
            e.accept()
            return
        if self._on_close_request is None:
            e.accept()
            return
        e.ignore()
        self._on_close_request()
