"""摆符助手入口：托盘常驻 + 全局热键 + 摆临时符页。

从「开心的工具箱」把「摆临时符」功能单独抽离：只保留该功能及其依赖
（录制 / 倍速回放 / 页签守卫 / 摆满检测 / 识别高亮 / 图标正黑册）。
"""
from __future__ import annotations

import os
import sys
import time
import traceback
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialog, QWidget

import settings as settings_mod
from hotkey import describe
from logger import log
from macro import MacroStore
from macro_page import MacroPage
from main_window import MainWindow
from paths import app_dir, log_dir
from tray import APP_NAME, APP_VER, Tray, make_icon


# --------------------------------------------------------------------- 崩溃取证
_FATAL_STREAM = None   # 保持打开：faulthandler 写入目标不能被回收
_ELEVATE_NOTE = ""     # 自动提权的结果说明（用于启动提示）


def _install_crash_diagnostics() -> None:
    """安装崩溃取证：Qt 消息 + faulthandler。

    windowed 版没有控制台；Qt 的 qFatal（0xC0000409）不会走 Python excepthook，
    靠 faulthandler 写 logs/fatal.log，Qt 消息写 runtime 日志。
    """
    global _FATAL_STREAM
    try:
        import faulthandler

        _FATAL_STREAM = open(log_dir() / "fatal.log", "a", buffering=1, encoding="utf-8")
        faulthandler.enable(file=_FATAL_STREAM, all_threads=True)
    except Exception:
        pass

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        levels = {
            QtMsgType.QtDebugMsg: "debug",
            QtMsgType.QtInfoMsg: "info",
            QtMsgType.QtWarningMsg: "warn",
            QtMsgType.QtCriticalMsg: "critical",
            QtMsgType.QtFatalMsg: "FATAL",
        }

        def _handler(mode, context, message):  # noqa: ANN001
            level = levels.get(mode, str(mode))
            if level == "debug":
                return
            try:
                log("  [qt:%s] %s" % (level, message))
            except Exception:
                pass

        qInstallMessageHandler(_handler)
    except Exception:
        pass


def _maybe_elevate() -> bool:
    """启动即请求管理员权限（config.json 的 request_admin，默认开）。

    必须在创建 QApplication 之前做：一旦先把托盘与热键注册起来再拉第二个
    管理员实例，两边会抢同一个热键、出现两个托盘图标。返回 True 表示已拉起
    管理员实例，当前进程应直接退出。
    """
    global _ELEVATE_NOTE
    try:
        if "--no-elevate" in sys.argv:
            return False
        cfg = settings_mod.load_config()
        if not bool(cfg.get("request_admin", True)):
            return False
        from elevation import is_elevated, relaunch_elevated

        if is_elevated():
            return False
        ok, note = relaunch_elevated()
        _ELEVATE_NOTE = note
        log("elevate requested ok=%s note=%s" % (ok, note))
        return ok
    except Exception as e:  # noqa: BLE001
        log("elevate 异常: %s" % e)
        return False


class App:
    """应用装配：主窗口（只一页）+ 热键 + 托盘 + 设置 + 关闭行为。"""

    def __init__(self, qapp: QApplication) -> None:
        self.qapp = qapp
        self.qapp.setQuitOnLastWindowClosed(False)
        self.config: Dict[str, Any] = settings_mod.load_config()
        self._active_page = 0

        self.main_win = MainWindow(
            theme=str(self.config.get("theme", "light")),
            on_open_settings=self.open_settings,
            on_close=self._on_main_close,
        )
        self.main_win.setWindowIcon(make_icon())

        # 托盘（先建好：页面里的 notify 直接指向它）
        self.tray = Tray(
            on_show_main=self.show_main,
            on_settings=self.open_settings,
            on_open_folder=self._open_folder,
            on_quit=self.quit,
        )
        self.tray.show()

        # 热键宿主：隐藏窗口，仅用于接收 Win32 WM_HOTKEY
        self._hk_host = QWidget(None, Qt.Tool)
        self._hk_host.setAttribute(Qt.WA_DontShowOnScreen, True)
        self._hk_host.setWindowTitle("CharmToolbox-hotkey-host")
        self._hk_host.resize(1, 1)
        self._hk_host.show()
        self._hk_host.winId()   # 强制创建原生窗口句柄

        # 摆临时符页（4 列 × 5 行位置格子，一格一动作）
        self.macro_store = MacroStore()
        self.macro_page = MacroPage(
            self.macro_store,
            {
                "record": str(self.config.get("macro_hotkey_record", "ctrl+r")),
                "play": str(self.config.get("macro_hotkey_play", "ctrl+p")),
                "stop": str(self.config.get("macro_hotkey_stop", "f11")),
            },
            notify=lambda t, m: self.tray.notify(t, m),
            minimize=self.minimize_main,
            round_target_ms=float(
                self.config.get("macro_round_target_ms", 120) or 120
            ),
            on_params_changed=self._save_macro_params,
            game_window=self.config.get("game_window") or None,
        )
        self.main_win.set_page(self.macro_page)
        # 2026-12-21：主窗口回到前台 / 从最小化恢复时重新识别并点亮格子
        self.main_win.window_activated.connect(self._on_main_activated)

        # 全局热键：组合键只向系统注册一次（Ctrl+R / Ctrl+P / F11），按页分发；
        # 停止键额外挂一条备用通道（keyhook + RegisterHotKey），防止钩子被系统摘掉。
        from hotkey_router import HotkeyRouter

        self.hk_router = HotkeyRouter()
        self.macro_page.start_hotkeys(
            self.qapp, self._hk_host, router=self.hk_router, page=0
        )
        stop_combo = str(self.config.get("macro_hotkey_stop", "f11") or "").strip().lower()
        if stop_combo:
            self.hk_router.request_backup(stop_combo)
        self.hk_router.set_active(0)
        try:
            methods = self.hk_router.start(self.qapp, self._hk_host)
            log("page hotkeys %s" % methods)
            failed = self.hk_router.failed()
            if failed:
                self.tray.notify(
                    "热键注册失败",
                    "%s 被其他程序占用，请到「设置 → 热键」修改后再启动"
                    % " / ".join(failed),
                )
        except Exception as e:  # noqa: BLE001
            log("page hotkeys 启动失败: %s" % e)

        self.macro_page._refresh_perm_hint()
        QTimer.singleShot(300, self._startup_check)
        QTimer.singleShot(0, self.show_main)

    # ------------------------------------------------------------ 启动自检
    def _startup_check(self) -> None:
        try:
            from elevation import is_elevated, integrity_rid

            log("privilege elevated=%s integrity=%s"
                % (is_elevated(), integrity_rid(os.getpid())))
            if not is_elevated():
                hint = (
                    "当前以普通权限运行：以管理员身份运行的游戏里的点击既录不到"
                    "也点不进去。"
                )
                if _ELEVATE_NOTE:
                    hint += "自动提权未成功（%s）" % _ELEVATE_NOTE
                else:
                    hint += "可在「设置 → 通用」勾选「启动时自动请求管理员权限」。"
                self.tray.notify("权限提示", hint)
        except Exception as e:  # noqa: BLE001
            log("privilege 自检失败: %s" % e)

    # ------------------------------------------------------------ 窗口
    def show_main(self) -> None:
        try:
            self.main_win.showNormal()
            self.main_win.raise_()
            self.main_win.activateWindow()
        except Exception as e:  # noqa: BLE001
            log("show_main failed: %s" % e)
            return
        # 2026-12-21：打开软件（启动时窗口第一次显示）或从托盘恢复，都重新识别一次
        # 并点亮格子；窗口没显示时 probe_on_focus 自己会跳过。
        page = getattr(self, "macro_page", None)
        if page is not None:
            page.probe_on_focus("show_main")

    def _on_main_activated(self) -> None:
        """主窗口回到前台 / 从最小化恢复：重新识别并点亮格子。"""
        page = getattr(self, "macro_page", None)
        if page is not None:
            page.probe_on_focus("activate")

    def minimize_main(self) -> None:
        """开始录制 / 回放时把主界面缩到任务栏，别挡住要点的游戏。

        只在窗口正显示着时才最小化；结束后不自动还原（点任务栏 / 托盘恢复）。
        """
        win = self.main_win
        try:
            if win.isVisible() and not win.isMinimized():
                win.showMinimized()
                log("main window minimized for macro")
        except Exception as e:  # noqa: BLE001
            log("minimize_main failed: %s" % e)

    # ------------------------------------------------------------ 参数落库
    def _save_macro_params(self, p: Dict[str, Any]) -> None:
        """摆临时符页改了参数（单轮时长上限）就落库。"""
        if "round_target_ms" in p:
            self.config["macro_round_target_ms"] = int(
                p.get("round_target_ms") or 120
            )
        try:
            settings_mod.save_config(self.config)
        except Exception as e:  # noqa: BLE001
            log("save macro params failed: %s" % e)

    def _apply_game_window(self) -> None:
        target = self.config.get("game_window") or None
        try:
            self.macro_page.set_game_window(dict(target) if target else None)
        except Exception as e:  # noqa: BLE001
            log("apply game window failed: %s" % e)

    # ------------------------------------------------------------ 主窗口关闭
    def _on_main_close(self) -> None:
        action = str(self.config.get("on_close", "ask"))
        if action == "exit":
            self.quit()
            return
        if action == "tray":
            self.main_win.hide()
            self.tray.notify("已托底到托盘", "双击托盘图标可重新打开主界面")
            return

        from close_confirm_dialog import CHOICE_EXIT, CHOICE_TRAY, CloseConfirmDialog

        dlg = CloseConfirmDialog(self.main_win)
        accepted = dlg.exec() == QDialog.Accepted
        if not accepted or dlg.choice not in (CHOICE_EXIT, CHOICE_TRAY):
            return
        choice = dlg.choice
        if dlg.remember:
            self.config["on_close"] = choice
            settings_mod.save_config(self.config)
        if choice == CHOICE_EXIT:
            self.quit()
        else:
            self.main_win.hide()
            self.tray.notify("已托底到托盘", "双击托盘图标可重新打开主界面")

    # ------------------------------------------------------------ 设置
    def open_settings(self) -> None:
        from settings_dialog import SettingsDialog

        old_hotkeys = (
            str(self.config.get("macro_hotkey_record", "ctrl+r")),
            str(self.config.get("macro_hotkey_play", "ctrl+p")),
            str(self.config.get("macro_hotkey_stop", "f11")),
        )
        dlg = SettingsDialog(self.config, parent=self.main_win)
        if dlg.exec() != QDialog.Accepted:
            return
        self._apply_config(dlg.result_config())
        new_hotkeys = (
            str(self.config.get("macro_hotkey_record", "ctrl+r")),
            str(self.config.get("macro_hotkey_play", "ctrl+p")),
            str(self.config.get("macro_hotkey_stop", "f11")),
        )
        if new_hotkeys != old_hotkeys:
            self.tray.notify(
                "热键已保存",
                "热键修改将在重启「%s」后生效" % APP_NAME,
            )

    def _apply_config(self, cfg: Dict[str, Any]) -> None:
        old_window = self.config.get("game_window")
        self.config.update(cfg)
        settings_mod.save_config(self.config)
        if self.config.get("game_window") != old_window:
            self._apply_game_window()
        mode = str(self.config.get("theme", "light"))
        self.main_win.apply_theme(mode)
        log("config saved theme=%s on_close=%s" % (mode, self.config.get("on_close")))

    # ------------------------------------------------------------ 其它
    def _open_folder(self) -> None:
        try:
            os.startfile(str(app_dir()))  # type: ignore[attr-defined]
        except Exception:
            pass

    def quit(self) -> None:
        try:
            self.macro_page.shutdown()
        except Exception:
            pass
        try:
            self.hk_router.stop()
        except Exception:
            pass
        try:
            self.main_win._force_close = True
            self.main_win.close()
        except Exception:
            pass
        try:
            self.tray.hide()
        except Exception:
            pass
        self.qapp.quit()


def main() -> int:
    _install_crash_diagnostics()

    if _maybe_elevate():
        return 0
    sys.argv = [a for a in sys.argv if a != "--no-elevate"]

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    try:
        app.setWindowIcon(make_icon())
    except Exception:
        pass

    handler = App(app)

    def _excepthook(etype, value, tb) -> None:
        try:
            (log_dir() / "error.log").write_text(
                "".join(traceback.format_exception(etype, value, tb)), encoding="utf-8"
            )
        except Exception:
            pass
        try:
            log("  uncaught %s: %s" % (etype.__name__, value))
        except Exception:
            pass

    sys.excepthook = _excepthook
    log("startup ver=%s qt=%s" % (APP_VER, __import__("PySide6").__version__))
    _ = handler
    return app.exec()


if __name__ == "__main__":
    # OCR 子进程模式（见 ocr_proxy / ocr_worker）
    if len(sys.argv) >= 3 and sys.argv[1] == "--ocr-worker":
        from ocr_worker import serve

        raise SystemExit(serve(sys.argv[2]))
    raise SystemExit(main())
