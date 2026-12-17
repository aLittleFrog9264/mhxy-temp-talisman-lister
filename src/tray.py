"""系统托盘：图标、菜单、气泡提示。"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QAction, QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF,
)
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

APP_NAME = "摆符助手"
APP_VER = "v1.0.0"


def make_icon(size: int = 64) -> QIcon:
    """优先加载随包分发的图标文件（assets/icon_256.png）；缺失时回退代码绘制。"""
    try:
        from paths import assets_dir

        png = assets_dir() / "icon_256.png"
        if png.exists():
            return QIcon(str(png))
    except Exception:
        pass

    # 回退：代码绘制（暖橙圆角底 + 白色工具箱）
    s = float(size)
    m = s / 64.0
    pix = QPixmap(int(s), int(s))
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#E8873A"))
    p.drawRoundedRect(2 * m, 2 * m, 60 * m, 60 * m, 13 * m, 13 * m)
    p.setPen(QPen(QColor("#FFFDF7"), max(1.6, 5 * m)))
    p.setBrush(Qt.NoBrush)
    p.drawPolyline(
        QPolygonF([QPointF(24 * m, 27 * m), QPointF(24 * m, 18 * m),
                   QPointF(40 * m, 18 * m), QPointF(40 * m, 27 * m)])
    )
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#FFFDF7"))
    p.drawRoundedRect(9 * m, 27 * m, 46 * m, 25 * m, 6 * m, 6 * m)
    p.setBrush(QColor("#C96A24"))
    p.drawRoundedRect(28 * m, 33 * m, 8 * m, 8 * m, 2 * m, 2 * m)
    p.end()
    return QIcon(pix)


class Tray(QSystemTrayIcon):
    def __init__(
        self,
        *,
        on_show_main: Callable[[], None],
        on_settings: Callable[[], None],
        on_open_folder: Callable[[], None],
        on_quit: Callable[[], None],
    ):
        super().__init__(make_icon())
        self._on_show_main = on_show_main
        self.setToolTip(f"{APP_NAME}（摆临时符）")

        menu = QMenu()

        act_main = QAction("主界面…", menu)
        act_main.triggered.connect(on_show_main)
        menu.addAction(act_main)

        act_settings = QAction("设置…", menu)
        act_settings.triggered.connect(on_settings)
        menu.addAction(act_settings)

        menu.addSeparator()

        act_folder = QAction("打开程序目录", menu)
        act_folder.triggered.connect(on_open_folder)
        menu.addAction(act_folder)

        menu.addSeparator()

        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(on_quit)
        menu.addAction(act_quit)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self._on_show_main()

    def notify(self, title: str, message: str) -> None:
        try:
            self.showMessage(title, message, make_icon(), 2000)
        except Exception:
            pass
