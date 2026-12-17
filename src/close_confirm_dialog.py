"""主界面点 ✕ 时的「退出 / 托底」询问框（2026-11-23 重做）。

原来用的是裸 `QMessageBox`：三行按钮左一个右一个、正文贴左边、没有一句说清两个
选择的后果，回车默认还落在「退出程序」上（手抖一下工具就没了）。用户要求
「这个退出提示页面也优化一下，文字该居中的居中，按钮看下能怎么优化」——所以改成
自己画的框：

* 标题、正文、勾选框、按钮全部居中；
* 两个选择各占一张卡片，卡片里一行说清「点了会怎样」；
* 按钮顺序按「越靠右越常用」：取消 / 退出程序（红）/ 托底到托盘（橙、默认回车）。
  回车 = 托底（安全），Esc = 取消，误触不会把工具关掉；
* 勾选框文案与原来一致（「下次默认此选择，不再询问」），选择仍写回 `on_close`。

调用方（`main.App._on_main_close`）负责悬浮窗的置顶让位与 `save_config`。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

CHOICE_EXIT = "exit"
CHOICE_TRAY = "tray"


class CloseConfirmDialog(QDialog):
    """关窗询问：`choice` 为 "exit" / "tray"，取消或 Esc 时为 ""。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("closeConfirm")
        self.setWindowTitle("关闭主界面")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setFixedWidth(430)
        self.choice = ""
        self.remember = False

        self.setStyleSheet(
            """
            QDialog#closeConfirm { background:#FFFFFF; }
            QLabel#ccTitle {
                color:#0F172A; font-size:16px; font-weight:700;
            }
            QLabel#ccBody { color:#475569; font-size:12px; }
            QWidget#ccCardTray {
                background:#ECFDF5; border:1px solid #0F766E; border-radius:9px;
            }
            QWidget#ccCardExit {
                background:#FEF2F2; border:1px solid #DC2626; border-radius:9px;
            }
            QLabel#ccCap      { color:#0F172A; font-size:13px; font-weight:700; }
            QLabel#ccCapTray  { color:#0F766E; font-size:13px; font-weight:700; }
            QLabel#ccCapExit  { color:#B91C1C; font-size:13px; font-weight:700; }
            QLabel#ccDesc     { color:#475569; font-size:12px; }
            QCheckBox#ccRemember { color:#475569; font-size:12px; }
            QPushButton#ccCancel {
                background:#E2E8F0; color:#0F172A; border:none; border-radius:7px;
                padding:9px 16px; font-size:13px; font-weight:600;
            }
            QPushButton#ccCancel:hover { background:#CBD5E1; }
            QPushButton#ccExit {
                background:#FFFFFF; color:#B91C1C; border:1px solid #FCA5A5;
                border-radius:7px; padding:9px 16px; font-size:13px; font-weight:600;
            }
            QPushButton#ccExit:hover { background:#FEE2E2; border-color:#EF4444; }
            QPushButton#ccTray {
                background:#0F766E; color:#FFFFFF; border:none; border-radius:7px;
                padding:9px 16px; font-size:13px; font-weight:700;
            }
            QPushButton#ccTray:hover { background:#115E59; }
            """
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(11)

        title = QLabel("⚠ 关闭主界面？")
        title.setObjectName("ccTitle")
        title.setAlignment(Qt.AlignCenter)
        outer.addWidget(title)

        body = QLabel("「退出程序」会停掉识别和抢购；「托底到托盘」留在后台继续跑。")
        body.setObjectName("ccBody")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignCenter)
        outer.addWidget(body)

        # ---- 两个选择各一张卡片，一句话说清后果
        outer.addWidget(self._card(
            "ccCardTray", "ccCapTray", "托底到托盘（继续识别）",
            "主界面收进托盘，识别、抢购、公示提醒照常跑；双击托盘图标回到界面。"))
        outer.addWidget(self._card(
            "ccCardExit", "ccCapExit", "退出程序（全部停止）",
            "识别和抢购立刻停下，进程结束；下次要用得重新打开工具。"))

        self.chk = QCheckBox("下次默认此选择，不再询问")
        self.chk.setObjectName("ccRemember")
        self.chk.setCursor(Qt.PointingHandCursor)
        # 勾选框里的文字由系统排版，居中靠外层再包一层
        chk_row = QHBoxLayout()
        chk_row.addStretch(1)
        chk_row.addWidget(self.chk)
        chk_row.addStretch(1)
        outer.addLayout(chk_row)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("ccCancel")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setMinimumSize(96, 38)
        self.btn_cancel.setToolTip("什么都不做，回到界面（Esc 同效）。")
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_exit = QPushButton("退出程序")
        self.btn_exit.setObjectName("ccExit")
        self.btn_exit.setCursor(Qt.PointingHandCursor)
        self.btn_exit.setMinimumSize(110, 38)
        self.btn_exit.clicked.connect(lambda: self._pick(CHOICE_EXIT))
        btns.addWidget(self.btn_exit)
        self.btn_tray = QPushButton("托底到托盘")
        self.btn_tray.setObjectName("ccTray")
        self.btn_tray.setCursor(Qt.PointingHandCursor)
        self.btn_tray.setMinimumSize(120, 38)
        self.btn_tray.setToolTip("后台继续识别；双击托盘图标回到界面。")
        self.btn_tray.setDefault(True)      # 回车 = 安全的一边，误触不会关掉工具
        self.btn_tray.clicked.connect(lambda: self._pick(CHOICE_TRAY))
        btns.addWidget(self.btn_tray)
        btns.addStretch(1)
        outer.addLayout(btns)

    # ------------------------------------------------------------------ 内部
    def _card(self, obj: str, cap_obj: str, cap: str, desc: str) -> QWidget:
        card = QWidget(self)
        card.setObjectName(obj)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(3)
        lbl_cap = QLabel(cap)
        lbl_cap.setObjectName(cap_obj)
        lbl_cap.setAlignment(Qt.AlignCenter)
        lay.addWidget(lbl_cap)
        lbl_desc = QLabel(desc)
        lbl_desc.setObjectName("ccDesc")
        lbl_desc.setWordWrap(True)
        lbl_desc.setAlignment(Qt.AlignCenter)
        lay.addWidget(lbl_desc)
        return card

    def _pick(self, choice: str) -> None:
        self.choice = choice
        self.remember = bool(self.chk.isChecked())
        self.accept()
