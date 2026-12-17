"""启动外壳：让「双击没反应」变成「看得见、能报上来」。

摆符助手（从「开心的工具箱」单独抽离）沿用的启动外壳：必须跑在一切之前，
所以只 import 标准库。做三件事：

  1. 立刻在程序目录 `logs/boot.log` 写一行启动面包屑（exe 路径、是否打包、
     Python 与 Windows 版本、是否管理员、命令行）。
  2. 装 `sys.excepthook` + `faulthandler`：windowed 版没有控制台，任何未捕获
     异常、乃至 PySide6 / onnxruntime 的 DLL 加载失败都要写文件并弹窗。
  3. 最后才 import main。

OCR 子进程（`--ocr-worker`）也走本文件，但它**不弹窗**：那是后台进程，
弹框会卡住识别流程，只写日志。
"""
from __future__ import annotations

import os
import sys
import time
import traceback

# OCR 子进程：只记日志，绝不弹窗
_IS_WORKER = "--ocr-worker" in sys.argv

_LOG_PATH = ""          # logs/boot.log 的绝对路径（拿不到就空）
_FATAL_STREAM = None    # faulthandler 的写入目标，必须保持打开


def _base_dir() -> str:
    """程序根目录（打包后 = exe 所在目录，与 paths.app_dir 保持一致）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pick_log_path() -> str:
    """优先写到程序目录；程序目录不可写时退到 %LOCALAPPDATA%。"""
    candidates = []
    try:
        candidates.append(os.path.join(_base_dir(), "logs"))
    except Exception:
        pass
    try:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        candidates.append(os.path.join(base, "CharmToolbox", "logs"))
    except Exception:
        pass
    for d in candidates:
        try:
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, "boot.log")
            with open(p, "a", encoding="utf-8"):
                pass
            return p
        except Exception:
            continue
    return ""


def _note(text: str) -> None:
    """写一行启动记录。日志不许影响启动，任何异常一律吞掉。"""
    if not _LOG_PATH:
        return
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (stamp, text))
    except Exception:
        pass


def _box(title: str, text: str) -> None:
    """不依赖 Qt 的错误弹窗（Qt 还没 import 或已崩时也要能弹）。"""
    try:
        import ctypes

        # MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x40000 | 0x10000)
    except Exception:
        pass


def _win_version() -> str:
    try:
        return "%s %s build %s" % (
            sys.getwindowsversion().major,
            sys.getwindowsversion().minor,
            getattr(sys.getwindowsversion(), "build", "?"),
        )
    except Exception:
        return "?"


def _is_admin() -> str:
    try:
        import ctypes

        return "yes" if ctypes.windll.shell32.IsUserAnAdmin() else "no"
    except Exception:
        return "?"


def _install_hooks() -> None:
    """未捕获异常 → 写 boot.log + 弹窗（后台子进程只写）。"""

    def _hook(etype, value, tb) -> None:  # noqa: ANN001
        text = "".join(traceback.format_exception(etype, value, tb))
        _note("未捕获异常 %s\n%s" % (getattr(etype, "__name__", etype), text))
        if not _IS_WORKER:
            tail = text.strip().splitlines()
            brief = "\n".join(tail[-12:])          # 只展示尾部，避免弹窗太长
            _box(
                "摆符助手 · 启动失败",
                "程序启动时出错，已写入日志：\n%s\n\n最近 12 行：\n%s\n\n"
                "把这个 boot.log 发给我就能定位。" % (_LOG_PATH or "(日志路径获取失败)", brief),
            )
        try:
            sys.__excepthook__(etype, value, tb)
        except Exception:
            pass

    sys.excepthook = _hook

    # 硬崩（访问冲突 / Qt qFatal / 0xC0000409）不会走 excepthook，只能靠它
    global _FATAL_STREAM
    try:
        import faulthandler

        if _LOG_PATH:
            _FATAL_STREAM = open(_LOG_PATH, "a", encoding="utf-8", buffering=1)
            faulthandler.enable(file=_FATAL_STREAM, all_threads=True)
            _note("faulthandler 已启用")
    except Exception:
        pass


def _note_env() -> None:
    """启动面包屑：一行看清「谁、在哪、什么环境」。"""
    try:
        argv = " ".join(sys.argv)
    except Exception:
        argv = "?"
    frozen = bool(getattr(sys, "frozen", False))
    _note("---- 启动 frozen=%s pid=%d ----" % (frozen, os.getpid()))
    _note("  exe=%s" % (sys.executable if frozen else sys.argv[0] if sys.argv else "?"))
    _note("  根目录=%s" % _base_dir())
    _note("  工作目录=%s" % (os.getcwd() if hasattr(os, "getcwd") else "?"))
    _note("  python=%s" % sys.version.replace("\n", " "))
    _note("  windows=%s 管理员=%s" % (_win_version(), _is_admin()))
    _note("  命令行=%s" % argv)
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        _note("  _MEIPASS=%s" % meipass)
    if frozen and meipass:
        inner = os.path.join(_base_dir(), "_internal")
        _note(
            "  _internal %s"
            % ("存在" if os.path.isdir(inner) else "不存在（若是绿色版，说明解压不完整）")
        )


def _run_worker() -> int:
    """OCR 子进程模式（与 main.py 的 `__main__` 分流逻辑保持一致）。"""
    try:
        from ocr_worker import serve
    except BaseException:
        traceback.print_exc()
        _note("ocr-worker 导入失败\n%s" % traceback.format_exc())
        return 2
    return int(serve(sys.argv[2]))


def run() -> int:
    global _LOG_PATH
    _LOG_PATH = _pick_log_path()
    _install_hooks()
    _note_env()

    if len(sys.argv) >= 3 and sys.argv[1] == "--ocr-worker":
        return _run_worker()

    try:
        import main as app_main
    except BaseException as e:  # noqa: BLE001
        _note("import main 失败: %s\n%s" % (e, traceback.format_exc()))
        if not _IS_WORKER:
            _box(
                "摆符助手 · 启动失败",
                "加载程序模块失败（通常是缺少运行库，或杀毒软件删了 "
                "_internal 里的文件）。\n\n%s\n\n完整记录：\n%s"
                % (e, _LOG_PATH or "(日志路径获取失败)"),
            )
        return 1

    _note("import main 完成，进入 main()")
    try:
        code = int(app_main.main())
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001
        _note("main() 抛异常: %s\n%s" % (e, traceback.format_exc()))
        raise
    _note("main() 返回 %d，进程退出" % code)
    return code


if __name__ == "__main__":
    raise SystemExit(run())
