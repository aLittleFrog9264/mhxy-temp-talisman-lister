"""独立进程里的 OCR 服务：让主进程**永远不 import onnxruntime**。

为什么必须单独一个进程（2026-11-11 用户实测报告 + 三轮量化诊断）：

    「点了 5-2 的，回到游戏只播放了一次没反应，然后 Alt+Tab 切不回工具箱，
      过了一会儿才开始循环播放 5-2」

日志实锤：`macro stall ocr loading` → `macro stall ocr loaded` 之间 **8.66 秒**，
watchdog 同时记下「主线程阻塞 8466ms」。原因不在模型本身（三个 session 各 0.1s），
而在 `import onnxruntime` 要加载一个 19MB 的 `onnxruntime_pybind11_state.pyd`：
本机装了火绒 + Defender 双实时防护，首次加载会被完整扫描 8~19 秒（同一文件在
缓存态只 0.28 秒），**且加载期间独占解释器锁** —— 界面、摆符点击线程一起停摆。

所以在**同进程内用线程加载永远解决不了**这个问题，只有把代价搬到别的进程里。
本模块就是这个子进程：它自己慢慢加载、慢慢识别，主进程只管收发。

协议：父进程先开一个 named pipe 并 accept，本进程启动后立刻连上去（在重活之前
连，保证父进程不用等 8~19 秒才 accept 成功），然后按 `op` 逐条处理：

    load      → 加载模型（首次可能很慢，父进程照常刷界面）
    line      → `OcrEngine.recognize_line`，返回 (text, score, confs)
    recognize → `OcrEngine.recognize` 整幅检测+识别（非珍记账用，返回带框的文本行）
    release   → 释放会话，还内存
    ping      → 探活
    bye       → 退出

**为什么不让父进程直接 import**：见上，`import` 那一刻整个进程都会停。
**为什么识别也放这里**：识别要读帧数据，图像经管道传过来只有几十 KB，
单次往返实测 2~4ms，比主线程里跑 10~20ms 的推理还划算；而且子进程卡住时父进程
能靠超时知道，不会连累界面。
"""
from __future__ import annotations

import sys
import traceback
from typing import Any, Callable, Dict, Optional


def handle(msg: Dict[str, Any], engine_holder: Dict[str, Any],
           factory: Callable[..., Any]) -> Dict[str, Any]:
    """处理一条请求。**纯函数式**（引擎放 `engine_holder`），便于测试直接调用。"""
    op = str(msg.get("op") or "")
    engine = engine_holder.get("engine")
    if op == "ping":
        return {"ok": True, "loaded": bool(engine is not None and engine.loaded)}
    if op == "load":
        if engine is None:
            engine = factory(**(msg.get("kw") or {}))
            engine_holder["engine"] = engine
        engine.ensure_loaded()
        return {"ok": True}
    if op == "release":
        if engine is None:
            return {"ok": True, "released": False}
        released = bool(engine.release())
        engine_holder["engine"] = None
        return {"ok": True, "released": released}
    if op == "line":
        if engine is None or not engine.loaded:
            return {"ok": False, "err": "识别模型未加载"}
        import numpy as np

        buf = msg.get("buf") or b""
        shape = tuple(int(n) for n in (msg.get("shape") or ()))
        if not buf or not shape:
            return {"ok": False, "err": "空图"}
        # frombuffer 是只读视图，cv2 的 resize 要求可写，必须 copy 一份
        img = np.frombuffer(buf, dtype=np.uint8).reshape(shape).copy()
        text, score, confs = engine.recognize_line(img)
        return {
            "ok": True,
            "text": str(text or ""),
            "score": float(score or 0.0),
            "confs": [float(c) for c in (confs or [])],
        }
    if op == "recognize":
        # 整幅检测 + 识别（非珍记账读「精灵问答」列表用）。
        # 与 `line` 的区别：这里要 det 先找出一行行文本，结果里带框；
        # 单帧 800×600 实测 0.4~1.2 秒，所以调用方（LedgerOcrThread）
        # 必须在后台线程里等，绝不能占 GUI 线程。
        if engine is None or not engine.loaded:
            return {"ok": False, "err": "识别模型未加载"}
        import numpy as np

        buf = msg.get("buf") or b""
        shape = tuple(int(n) for n in (msg.get("shape") or ()))
        if not buf or not shape:
            return {"ok": False, "err": "空图"}
        img = np.frombuffer(buf, dtype=np.uint8).reshape(shape).copy()
        results = engine.recognize(
            img, precise=bool(msg.get("precise", True))
        )
        items = []
        for r in results or []:
            try:
                box = np.asarray(r.get("box"), dtype=float).tolist()
            except Exception:                    # noqa: BLE001
                box = []
            items.append(
                {
                    "text": str(r.get("text") or ""),
                    "score": float(r.get("score") or 0.0),
                    "box": box,
                }
            )
        return {"ok": True, "items": items}
    return {"ok": False, "err": "未知指令：%s" % op}


def serve(addr: str, factory: Optional[Callable[..., Any]] = None) -> int:
    """子进程主循环：连上父进程 → 逐条处理 → `bye` 或管道断开时退出。"""
    from multiprocessing.connection import Client

    if factory is None:
        def factory(**kw):                     # noqa: F811 - 默认实现
            from ocr_engine import OcrEngine

            return OcrEngine(**kw)

    # 先连，再做重活：父进程 accept 只需毫秒级，不会误判「子进程没起来」
    conn = Client(addr)
    holder: Dict[str, Any] = {"engine": None}
    try:
        while True:
            try:
                msg = conn.recv()
            except (EOFError, OSError):
                return 0                       # 父进程关掉了管道，正常退出
            if not isinstance(msg, dict):
                continue
            if str(msg.get("op") or "") == "bye":
                return 0
            try:
                res = handle(msg, holder, factory)
            except Exception as e:             # noqa: BLE001
                res = {
                    "ok": False,
                    "err": "%s: %s" % (type(e).__name__, e),
                    "tb": traceback.format_exc()[-2000:],
                }
            try:
                conn.send(res)
            except (EOFError, OSError):
                return 0
    finally:
        try:
            conn.close()
        except Exception:                      # noqa: BLE001
            pass


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return 2
    return serve(args[0])


if __name__ == "__main__":                     # pragma: no cover - 子进程入口
    raise SystemExit(main())
