"""OCR 引擎的进程外代理：主进程里调用它，真正的 onnxruntime 跑在子进程。

背景与实测数据见 `ocr_worker.py` 文件头：`import onnxruntime` 在本机（火绒 +
Defender 双实时防护）首次要 **8~19 秒**，期间独占解释器锁，把界面和摆符点击
线程一起冻住。日志里那 8.66 秒「主线程阻塞」就是这么来的。

所以主进程**一行都不 import onnxruntime**，只通过 named pipe 跟子进程说话。
`RemoteOcrEngine` 刻意做成和 `OcrEngine` 同名的接口（`loaded` /
`ensure_loaded()` / `recognize_line()` / `recognize()` / `release()`），调用方无感：

    engine = RemoteOcrEngine()          # 创建时**不**拉子进程，零成本
    engine.ensure_loaded()              # 拉子进程 + 传 load（可放线程里等，界面不冻）
    text, score, confs = engine.recognize_line(img_bgr)
    items = engine.recognize(img_bgr)    # 整幅检测+识别（非珍记账，重活）
    engine.close()                      # 退出时调用

注意 `ensure_loaded()` 会阻塞到子进程把模型读完（首次可能 20 秒），因此**必须
在后台线程里调用**——但和以前不同，这 20 秒只阻塞调用它的那个线程，主线程和
摆符点击线程完全不受影响。
"""
from __future__ import annotations

import atexit
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

# accept 超时：子进程要从「python 启动」跑到「连上管道」，正常 <1.5 秒；
# 被安全软件拖慢时也不会太久（重活都在连上之后）。
_ACCEPT_TIMEOUT = 30.0
# 加载超时：本机最坏实测 19.5 秒，留足余量（安全软件扫描 + 三个 session 构造）。
_LOAD_TIMEOUT = 180.0
# 单次识别超时：正常 5~25ms，超过这个数说明子进程已经卡死，宁可报错也不拖住主线程。
_LINE_TIMEOUT = 15.0
# 整幅检测+识别（非珍记账）：800×600 实拍 0.4~1.2 秒；整窗（1920×1080）
# 最坏 3~5 秒，60 秒足够覆盖安全软件卡顿，又不会让界面无限等下去。
_RECOGNIZE_TIMEOUT = 60.0

# 所有活着的代理（退出时统一收尸，避免留下孤儿进程）
_LIVE: List["RemoteOcrEngine"] = []
_LIVE_LOCK = threading.Lock()


def _worker_cmd() -> List[str]:
    """怎么拉起子进程（返回的命令行**不含**管道地址，地址由 `_spawn` 追加）。

    打包后是「自身 exe + 参数」，开发态是「python [+pythonw] + 脚本」。
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ocr-worker"]
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr_worker.py")
    return [sys.executable, script]


def _new_addr() -> str:
    return r"\\.\pipe\mhxy_ocr_%d_%d" % (os.getpid(), int(time.time() * 1000) % 100000)


class RemoteOcrEngine:
    """`OcrEngine` 的跨进程替身（接口一致，行为一致，只是推理在别的进程里跑）。"""

    def __init__(
        self,
        *,
        kw: Optional[Dict[str, Any]] = None,
        cmd: Optional[List[str]] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._kw = dict(kw or {})        # 传给子进程里 OcrEngine(...) 的参数
        self._cmd = list(cmd or [])      # 仅测试用：自定义子进程命令
        self._log = log
        self._proc: Optional[subprocess.Popen] = None
        self._conn = None
        self._addr = ""
        self._ready = False
        self._dead = False
        self._lock = threading.RLock()

    # ------------------------------------------------------------ 生命周期
    @property
    def loaded(self) -> bool:
        return self._ready

    @property
    def alive(self) -> bool:
        """子进程还活着吗（用来区分「没启动」和「启动后崩了」）。"""
        return self._proc is not None and self._proc.poll() is None

    def _say(self, msg: str) -> None:
        if self._log is not None:
            try:
                self._log(msg)
            except Exception:            # noqa: BLE001
                pass

    def _spawn(self) -> None:
        """拉起子进程并连上管道。耗时约 0.3~1.5 秒（安全软件拖慢时更久）。"""
        from multiprocessing.connection import Listener

        self._addr = _new_addr()
        listener = Listener(self._addr, family="AF_PIPE")
        cmd = list(self._cmd or _worker_cmd()) + [self._addr]
        flags = 0
        if os.name == "nt":
            # 别弹黑框（父进程是 pythonw 时本就不会弹，这里兜底）
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        t0 = time.perf_counter()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        box: Dict[str, Any] = {}

        def _accept() -> None:
            try:
                box["conn"] = listener.accept()
            except Exception as e:       # noqa: BLE001
                box["err"] = e

        th = threading.Thread(target=_accept, daemon=True)
        th.start()
        th.join(_ACCEPT_TIMEOUT)
        if "conn" not in box:
            try:
                self._kill()
            finally:
                listener.close()
            raise RuntimeError(
                "OCR 子进程连接超时（%s）" % (box.get("err") or "%.0fs" % _ACCEPT_TIMEOUT)
            )
        listener.close()
        self._conn = box["conn"]
        _register(self)                  # 登记：退出时统一收尸，绝不留孤儿进程
        self._say("ocr worker up in %.2fs pid=%s" % (
            time.perf_counter() - t0, self._proc.pid if self._proc else "?"))

    def ensure_loaded(self) -> None:
        """阻塞到模型可用（首次可能很久）。**请在后台线程里调用。**"""
        with self._lock:
            if self._ready:
                return
            if self._dead:
                raise RuntimeError("OCR 子进程已失效")
            if self._conn is None:
                self._spawn()
            t0 = time.perf_counter()
            res = self._request({"op": "load", "kw": self._kw}, _LOAD_TIMEOUT)
            if not res.get("ok"):
                raise RuntimeError(str(res.get("err") or "识别模型加载失败"))
            self._ready = True
            self._say("ocr worker model ready in %.2fs" % (time.perf_counter() - t0))

    def release(self) -> bool:
        """释放子进程里的会话（下次识别由子进程自动重载）。"""
        with self._lock:
            if self._conn is None or not self._ready:
                return False
            try:
                res = self._request({"op": "release"}, _LINE_TIMEOUT)
            except Exception:            # noqa: BLE001
                return False
            self._ready = False
            return bool(res.get("released"))

    def close(self) -> None:
        """退出时调用：通知子进程退出并回收（不留孤儿进程）。"""
        with self._lock:
            conn = self._conn
            self._conn = None
            self._ready = False
            self._dead = True
            if conn is not None:
                try:
                    conn.send({"op": "bye"})
                except Exception:        # noqa: BLE001
                    pass
                try:
                    conn.close()
                except Exception:        # noqa: BLE001
                    pass
            proc = self._proc
            self._proc = None
            if proc is not None and proc.poll() is None:
                try:
                    proc.wait(timeout=1.0)
                except Exception:        # noqa: BLE001
                    pass
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:        # noqa: BLE001
                    pass
        with _LIVE_LOCK:
            if self in _LIVE:
                _LIVE.remove(self)

    # ---------------------------------------------------------------- 推理
    def recognize_line(self, img_bgr: np.ndarray) -> Tuple[str, float, List[float]]:
        """语义与 `OcrEngine.recognize_line` 完全一致：返回 (文本, 置信度, 逐字置信)。"""
        img = np.ascontiguousarray(img_bgr)
        if img.dtype != np.uint8:
            img = img.astype(np.uint8)
        if img.ndim != 3 or img.size == 0:
            raise ValueError("识别图必须是 HxWx3 的 BGR 图")
        res = self._request(
            {"op": "line", "buf": img.tobytes(), "shape": tuple(img.shape)},
            _LINE_TIMEOUT,
        )
        if not res.get("ok"):
            raise RuntimeError(str(res.get("err") or "识别失败"))
        return (
            str(res.get("text") or ""),
            float(res.get("score") or 0.0),
            [float(c) for c in (res.get("confs") or [])],
        )

    def forget_detection(self) -> None:
        """兼容 `OcrEngine` 的接口：子进程侧无需清理（识别线检测不做框缓存）。"""

    def recognize(
        self, img_bgr: np.ndarray, *, precise: bool = True
    ) -> List[Dict[str, Any]]:
        """整幅检测 + 识别，语义与 `OcrEngine.recognize` 一致。

        只有「非珍记账」用得到：它需要先 det 找出一行行文本，再逐行 rec。
        注意这是**重活**（0.4~5 秒），调用方必须放在后台线程里，别占 GUI 线程。
        """
        img = np.ascontiguousarray(img_bgr)
        if img.dtype != np.uint8:
            img = img.astype(np.uint8)
        if img.ndim != 3 or img.size == 0:
            raise ValueError("识别图必须是 HxWx3 的 BGR 图")
        res = self._request(
            {
                "op": "recognize",
                "buf": img.tobytes(),
                "shape": tuple(int(v) for v in img.shape),
                "precise": bool(precise),
            },
            _RECOGNIZE_TIMEOUT,
        )
        if not res.get("ok"):
            raise RuntimeError(str(res.get("err") or "识别失败"))
        out: List[Dict[str, Any]] = []
        for it in res.get("items") or []:
            if not isinstance(it, dict):
                continue
            out.append(
                {
                    "text": str(it.get("text") or ""),
                    "score": float(it.get("score") or 0.0),
                    "box": np.asarray(it.get("box") or [], dtype=float),
                }
            )
        return out

    # ---------------------------------------------------------------- 管道
    def _request(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        with self._lock:
            conn = self._conn
            if conn is None:
                raise RuntimeError("OCR 子进程未启动")
            try:
                conn.send(payload)
            except Exception as e:       # noqa: BLE001
                self._mark_dead()
                raise RuntimeError("OCR 子进程通信失败：%s" % e)
            try:
                ok = conn.poll(timeout)
            except Exception as e:       # noqa: BLE001 - 管道被掐/子进程崩了
                self._mark_dead()
                raise RuntimeError("OCR 子进程通信断开：%s" % e)
            if not ok:
                self._mark_dead()
                raise RuntimeError("OCR 子进程响应超时（%.0fs）" % timeout)
            try:
                res = conn.recv()
            except Exception as e:       # noqa: BLE001
                self._mark_dead()
                raise RuntimeError("OCR 子进程已退出：%s" % e)
            if not isinstance(res, dict):
                raise RuntimeError("OCR 子进程返回异常数据")
            return res

    def _mark_dead(self) -> None:
        self._dead = True
        self._ready = False

    def kill_now(self) -> None:
        """立刻掐掉子进程（退出清理专用）。

        加锁等待中的调用（比如正在等 load 回包的线程）会因为管道断开立刻失败返回，
        不必陪着模型读完——这就是把加载放到子进程换来的好处。
        """
        self._mark_dead()
        self._kill()

    def _kill(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:            # noqa: BLE001
                pass


def close_all() -> None:
    """退出前收尸（主窗口 shutdown 与 atexit 都会调，重复调用安全）。"""
    with _LIVE_LOCK:
        engines = list(_LIVE)
    for e in engines:
        try:
            e.close()
        except Exception:                # noqa: BLE001
            pass


def _register(engine: RemoteOcrEngine) -> RemoteOcrEngine:
    with _LIVE_LOCK:
        _LIVE.append(engine)
    return engine


atexit.register(close_all)


def make_engine(**kw: Any) -> RemoteOcrEngine:
    """工厂：按 `OcrEngine(**kw)` 的参数创建代理（子进程里才真正建引擎）。"""
    return RemoteOcrEngine(kw=kw)
