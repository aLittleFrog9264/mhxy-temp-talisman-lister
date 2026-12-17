"""「选取截图窗口」对话框：像 OBS 的窗口源那样，列出现有窗口让用户点一个。

为什么不自动取前台窗口（2026-11-09 用户确认要「像 OBS 那样直接选取」）：
命中往往就发生在弹通知、切窗口的瞬间，那一刻的前台窗口未必是游戏，截错对象
等于白留档。让用户指一次、之后按指纹找回（exe + 窗口类），既不怕窗口拖动/
改分辨率/重开游戏，也不会截错。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

import macro


class WindowPickerDialog(QDialog):
    """列窗口 → 选一个 → 返回它的指纹（dict）。"""

    def __init__(
        self,
        parent=None,
        current: Optional[Dict[str, Any]] = None,
        *,
        title: str = "选取截图窗口",
        hint: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle(str(title))
        self.resize(640, 430)
        self._current = dict(current or {})
        self._chosen: Optional[Dict[str, Any]] = None
        self._wins: List[Dict[str, Any]] = []

        root = QVBoxLayout(self)
        hint_label = QLabel(
            hint or (
                "选一个窗口（通常就是游戏客户端）。之后命中截图只截这个窗口，"
                "含标题栏与边框。\n窗口拖动、改大小、重开游戏都会自动重新找到它。"
            )
        )
        hint_label.setWordWrap(True)
        root.addWidget(hint_label)

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.itemDoubleClicked.connect(lambda _i: self._accept())
        root.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.btn_refresh = QPushButton("刷新列表")
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.setToolTip("新开的窗口不会自动出现，点这里重新扫一遍。")
        self.btn_refresh.clicked.connect(self.reload)
        row.addWidget(self.btn_refresh)
        row.addStretch(1)
        self.btns = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        self.btns.button(QDialogButtonBox.Ok).setText("就用这个")
        self.btns.button(QDialogButtonBox.Cancel).setText("取消")
        self.btns.accepted.connect(self._accept)
        self.btns.rejected.connect(self.reject)
        row.addWidget(self.btns)
        root.addLayout(row)

        self.reload()

    # ------------------------------------------------------------------ 列表
    def reload(self) -> None:
        self._wins = macro.list_windows()
        self.list.clear()
        want_exe = str(self._current.get("exe") or "").lower()
        want_cls = str(self._current.get("cls") or "")
        for i, w in enumerate(self._wins):
            label = str(w.get("title") or "").strip() or "(无标题)"
            exe = str(w.get("exe") or "")
            if exe:
                label += "    —  " + exe
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, i)
            self.list.addItem(item)
            # 上次选过的那一个默认高亮，省得每次重新找
            if want_exe and exe.lower() == want_exe and (
                not want_cls or str(w.get("cls") or "") == want_cls
            ):
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)

    def _accept(self) -> None:
        item = self.list.currentItem()
        if item is None:
            self.reject()
            return
        try:
            w = self._wins[int(item.data(Qt.UserRole))]
        except (TypeError, ValueError, IndexError):
            self.reject()
            return
        fp = None
        if w.get("hwnd"):
            try:
                fp = macro.fingerprint_of(int(w["hwnd"]))
            except Exception:  # noqa: BLE001
                fp = None
        self._chosen = fp or {
            "exe": w.get("exe") or "",
            "cls": w.get("cls") or "",
            "title": w.get("title") or "",
        }
        self.accept()

    def chosen(self) -> Optional[Dict[str, Any]]:
        return self._chosen
