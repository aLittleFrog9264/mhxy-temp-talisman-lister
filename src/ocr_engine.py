"""OCR 推理引擎：直接基于 onnxruntime 运行 PP-OCRv6 (det + cls + rec)。

不依赖 rapidocr 等第三方封装，模型与字典直接复用（与水水工具箱同源），
保证识别效果一致且打包体积可控。

推理管线：
    输入 BGR 图
      -> det  ：DB 文本检测，输出若干文本行四边形
      -> cls  ：方向分类，必要时旋转 180°
      -> rec  ：CRNN + CTC 识别，输出文本与置信度
"""
from __future__ import annotations

import gc
import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from paths import ocr_dir

BoxType = np.ndarray  # (4, 2) float32

# 会话附加配置：关闭 ORT 线程池自旋（见 ensure_loaded 注释）。
# 抽成模块常量，便于测试断言「低占用开关确实开着」。
SESSION_EXTRAS = {
    "session.intra_op.allow_spinning": "0",
    "session.inter_op.allow_spinning": "0",
}


class OcrEngine:
    def __init__(
        self,
        model_dir: Optional[str] = None,
        *,
        num_threads: int = 0,
        det_limit_side: int = 960,
        det_fast_side: int = 320,
        det_thresh: float = 0.3,
        box_thresh: float = 0.5,
        unclip_ratio: float = 1.6,
        rec_height: int = 48,
        reuse_detection: bool = True,
        reuse_min_score: float = 0.8,
        debug: bool = False,
    ) -> None:
        self.dir = str(model_dir or ocr_dir())
        # 线程数：默认取「核数的 1/4，且不超过 4」。
        # 2026-10-17 实测（16 线程机器、317×228 识别区）：
        #   intra_op=8 + 自旋 → wall 1161ms / cpu 12.9s（等效 11 核，游戏必卡）
        #   intra_op=4 + 关自旋 → wall  780ms / cpu  2.3s（等效 2.9 核，反而更快）
        # 多线程收益在 4 线程后饱和，再多只是抢 CPU，故默认刻意保守；
        # 需要更快可把 config.ocr_threads 设大（0 = 自动）。
        cores = os.cpu_count() or 4
        self.num_threads = int(num_threads) or max(2, min(4, cores // 4))
        # OpenCV 默认会按核数开线程池，resize/cvtColor 时同样抢满 CPU；
        # 识别区只有几百像素，单线程足够，统一关掉内部并行。
        try:
            import cv2 as _cv2

            _cv2.setNumThreads(1)
        except Exception:
            pass
        self.det_limit_side = det_limit_side
        # 快速档检测尺寸：先用它跑一次检测，命中即用（det 是唯一性能瓶颈，
        # 输入长边 384→320 可省约 33% 时间，256 可省约 59%，192 可省约 78%）。
        # 快速档一个框都没检到时自动回退到 det_limit_side 精度档重跑，保证不丢结果。
        self.det_fast_side = int(det_fast_side or 0)
        self.det_thresh = det_thresh
        self.box_thresh = box_thresh
        self.unclip_ratio = unclip_ratio
        self.rec_height = rec_height
        # 检测框复用：识别区固定（用户框选一次后内容位置不变），
        # 上次的检测框可扩成整行条带直接喂 rec，完全跳过 det（省 ~2/3 耗时）。
        # 任何可疑迹象（置信度低 / 文本不含数字）都会回退到完整检测。
        self.reuse_detection = bool(reuse_detection)
        self.reuse_min_score = float(reuse_min_score)
        self.debug = debug
        # 运行统计（供日志/测试观察）
        self.last_det_side = 0
        self.fallback_used = False
        self.reuse_hit = False
        # 上一次没能复用检测框的原因（hit / no_cache / shape_changed /
        # band_empty / low_score / empty_text / validator / precise / off）
        # 只用于日志取证：排查「为什么每次都重新检测」时不用猜。
        self.reuse_reason = ""

        self._ready = False
        self._sessions: Dict[str, Any] = {}
        self._chars: List[str] = []
        self._dict_size = 0
        self._cached_boxes: Optional[List[BoxType]] = None
        self._cached_shape: Optional[Tuple[int, int]] = None
        # 上次完整检测的文本序列：复用路径用它判断「画面到底有没有变」
        self._cached_texts: Optional[Tuple[str, ...]] = None

    # ------------------------------------------------------------------ 加载
    def ensure_loaded(self) -> None:
        if self._ready:
            return
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = self.num_threads
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # 降内存：关闭 CPU 内存池 + 内存复用模式，单线程 inter-op、顺序执行。
        # 实测：识别区 449×425 时，常驻内存由 ~342MB 降到 ~130MB，且更快
        # （不做限制时内存池会随输入尺寸增长，多次识别后阶梯式上涨）。
        so.enable_cpu_mem_arena = False
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.inter_op_num_threads = 1
        # intra_op=4 → 212ms、=8 → 152ms、=16 → 246ms（超订阅反而变慢）。
        # 上限仍取 8，但实际值由 self.num_threads 决定（默认 4）。
        so.intra_op_num_threads = min(8, self.num_threads)
        # **关闭 intra-op 线程池自旋**（2026-10-17）：onnxruntime 的线程默认
        # 会「自旋等任务」，小图短推理期间空转烧 CPU——实测单次识别 CPU 从
        # 12.9s 降到 3.4s，且 wall time 反而从 1161ms 降到 640ms。
        try:
            for key, value in SESSION_EXTRAS.items():
                so.add_session_config_entry(key, value)
        except Exception:
            pass
        providers = ["CPUExecutionProvider"]

        det_path = self._find("det")
        rec_path = self._find("rec")
        cls_path = self._find("cls")
        dict_path = self._find_dict()

        self._sessions["det"] = ort.InferenceSession(det_path, so, providers=providers)
        self._sessions["rec"] = ort.InferenceSession(rec_path, so, providers=providers)
        if cls_path:
            try:
                self._sessions["cls"] = ort.InferenceSession(cls_path, so, providers=providers)
            except Exception:
                self._sessions.pop("cls", None)

        with open(dict_path, "r", encoding="utf-8") as f:
            self._chars = [line.rstrip("\r\n") for line in f]
        self._ready = True

    # ------------------------------------------------------------ 生命周期
    @property
    def loaded(self) -> bool:
        """模型是否已常驻内存。"""
        return self._ready

    def release(self) -> bool:
        """释放模型会话，把内存还给系统。

        下次识别会自动重新加载（约 0.5s）。实测可回落 ~40MB（模型占 ~67MB，
        剩余部分为 onnxruntime 动态库自身，已加载后不再归还）。
        """
        if not self._ready:
            return False
        self._sessions.clear()
        self._chars = []
        self._ready = False
        self.forget_detection()
        gc.collect()
        return True

    def _find(self, kind: str) -> str:
        files = os.listdir(self.dir)
        for fn in files:
            low = fn.lower()
            if not low.endswith(".onnx"):
                continue
            if kind == "det" and ("det" in low or "ppocrv6_det" in low):
                return os.path.join(self.dir, fn)
            if kind == "rec" and "rec" in low:
                return os.path.join(self.dir, fn)
            if kind == "cls" and "cls" in low:
                return os.path.join(self.dir, fn)
        raise FileNotFoundError(f"未找到 {kind} 模型（目录：{self.dir}）")

    def _find_dict(self) -> str:
        for fn in os.listdir(self.dir):
            if fn.lower().endswith(".txt") and "dict" in fn.lower():
                return os.path.join(self.dir, fn)
        raise FileNotFoundError(f"未找到字典文件（目录：{self.dir}）")

    # ------------------------------------------------------------------ 入口
    def recognize(
        self, img_bgr: np.ndarray, *, validator=None, precise: bool = False
    ) -> List[Dict[str, Any]]:
        """返回 [{'box':(4,2), 'text':str, 'score':float}, ...]，按阅读顺序。

        validator: 可选回调，接收识别出的文本列表，返回是否「可信」。
                   仅在检测框复用路径上用于判断能否沿用上次的框
                   （例如「文本里必须出现数字」）。返回 False 则回退完整检测。
        precise:   精确模式——跳过检测框复用、直接用精度档检测。
                   供上层在「结果校验不过」时重试用，宁可慢一次也不给错结果。
        """
        self.ensure_loaded()
        if img_bgr is None or img_bgr.size == 0:
            return []

        self.reuse_hit = False
        self.reuse_reason = ""
        # 1) 尝试复用上次的检测框（跳过 det，det 占单次耗时约 2/3）
        if precise:
            self.reuse_reason = "precise"
        elif not self.reuse_detection:
            self.reuse_reason = "off"
        elif not self._cached_boxes:
            self.reuse_reason = "no_cache"
        elif self._cached_shape != img_bgr.shape[:2]:
            self.reuse_reason = "shape_changed"
        else:
            # 直接用缓存的检测框：裁剪统一走 _recognize_boxes 内部的
            # _crop_band（横向铺满 + 纵向 ±15%），与完整检测路径**逐像素等价**。
            # 2026-10-17 事故：这里曾先调 _expand_cached 展开一次，_crop_band
            # 又展开一次，条带高度 33px→45px 把邻行卷进来，复用结果比完整
            # 检测差一大截（「区区」→「区区区底」），于是永远过不了置信度
            # 闸门——复用形同虚设。**不要再在这里做任何纵向扩张**。
            results = self._recognize_boxes(img_bgr, [b.copy() for b in self._cached_boxes])
            ok, why = self._reuse_check(results, validator)
            if ok:
                self.reuse_hit = True
                self.reuse_reason = "hit"
                return results
            self.reuse_reason = why

        # 2) 完整流程：文本检测 + 识别
        boxes = self._detect(img_bgr, precise=precise)
        if not boxes:
            self._cached_boxes = None
            self._cached_shape = None
            self._cached_texts = None
            return []
        results = self._recognize_boxes(img_bgr, boxes)
        self._cached_boxes = [b.copy() for b in boxes]
        self._cached_shape = img_bgr.shape[:2]
        self._cached_texts = tuple(r["text"] for r in results if r["text"])
        return results

    def recognize_line(self, img_bgr: np.ndarray) -> Tuple[str, float, List[float]]:
        """把整幅图当「一行文本」直接识别：**跳过 det 与 cls**。

        用途：抢购时价格数字的位置是用户框死的，不需要检测找框，也不需要
        判方向。实测（2026-11-09，125×42 的价格区）：
            完整流程 16~30ms → 本路径 6.9~7.9ms，结果同为 '28,004'。
        det 是唯一性能瓶颈，跳过它相当于把每轮识别的开销压到可忽略。

        刻意**不读写** `_cached_boxes` / `_cached_texts` 等缓存：本方法会被
        RushPlayer 线程高频调用，若与地图识别的完整流程共用缓存会互相踩。

        返回 (文本, 平均置信度, 逐字符置信度)。
        """
        self.ensure_loaded()
        if img_bgr is None or img_bgr.size == 0:
            return "", 0.0, []
        # 与 _recognize_boxes 一致的小字增强：rec 输入高 48px，
        # 图只有 30 来像素时先三次插值放大，细笔画更清楚。
        ch = img_bgr.shape[0]
        if ch and ch < 32:
            scale = min(4.0, 32.0 / ch)
            img_bgr = cv2.resize(
                img_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
            )
        out = self._recognize_batch([img_bgr])
        if not out:
            return "", 0.0, []
        text, score, confs = out[0]
        return text, float(score), [float(c) for c in confs]

    def _recognize_boxes(
        self, img: np.ndarray, boxes: Sequence[BoxType]
    ) -> List[Dict[str, Any]]:
        """按给定框裁剪并识别（检测与复用两条路径共用）。

        裁剪统一用「整行条带」：y 取检测框范围（留余量），x 铺满整幅宽度。
        原因（2026-10-13 事故分析）：任务小字（约 14px）在快速档检测
        （长边 320）下产出的框会把**末尾数字整段切掉**（实测「130,72」
        真实宽 61px，框只有 42px），rec 拿到的图里根本没有「2」，
        于是自信地读出 130,7。x 铺满后不再依赖框的横向精度，
        与检测框复用路径的行为也完全一致。
        """
        results: List[Dict[str, Any]] = []
        cropped: List[Tuple[BoxType, np.ndarray]] = []
        for box in boxes:
            crop = self._crop_band(img, box)
            if crop is None or crop.size == 0:
                continue
            crop = self._maybe_rotate(crop)
            # 小字号增强：游戏任务追踪的文字通常只有 12~16px 高，
            # 直接线性缩放到 rec 输入高度 48 会糊掉细笔画。先用三次
            # 插值放大到 ≥32px 高再进 rec，低分辨率细节保留明显更好。
            ch = crop.shape[0]
            if ch < 32:
                scale = min(4.0, 32.0 / ch)
                crop = cv2.resize(
                    crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
                )
            cropped.append((box, crop))

        if not cropped:
            return []

        texts = self._recognize_batch([c for _, c in cropped])
        for (box, _), (text, score, confs) in zip(cropped, texts):
            if text:
                results.append(
                    {
                        "box": box,
                        "text": text,
                        "score": float(score),
                        # 字符级置信度，与 text 逐字符对齐：
                        # 上层用它判断坐标数字是否「读得勉强」，不足则精确重试
                        "char_confs": [float(c) for c in confs],
                    }
                )

        results.sort(key=lambda r: (_min_y(r["box"]), _min_x(r["box"])))
        return results

    def _reuse_ok(self, results: List[Dict[str, Any]], validator) -> bool:
        """复用路径的接受条件：画面没变 + 通过业务校验。"""
        return self._reuse_check(results, validator)[0]

    def _reuse_check(self, results: List[Dict[str, Any]], validator) -> Tuple[bool, str]:
        """判断能否沿用上次的检测框，返回 (是否接受, 拒绝原因)。

        主判据是「文本序列与上次完整检测完全一致」：既然复用路径的裁剪与
        完整检测逐像素等价，文本一致就说明画面确实没变（任务文字没更新），
        直接采信即可；文本不同则无法区分「画面变了」还是「检测框错位」，
        一律回退完整检测——宁可多花一次 det，也不给错坐标。

        旧实现用「所有行置信度 ≥ reuse_min_score」把关，但真实截图里总有
        一两行糊字（实测 0.767），导致复用永不命中（2026-10-17 取证）。
        置信度只作为兜底：既没有缓存文本、又整体读得很勉强时才拒绝。
        """
        scored = [r for r in results if r["text"]]
        if not scored:
            return False, "empty_text"
        texts = tuple(r["text"] for r in scored)
        if self._cached_texts is not None:
            if texts != self._cached_texts:
                return False, "text_changed"
        elif min(r["score"] for r in scored) < self.reuse_min_score:
            return False, "low_score"
        if validator is not None and not validator([r["text"] for r in scored]):
            return False, "validator"
        return True, ""

    def forget_detection(self) -> None:
        """丢弃缓存的检测框（例如识别区变更、地图库重载后调用）。"""
        self._cached_boxes = None
        self._cached_shape = None
        self._cached_texts = None

    def _crop_band(self, img: np.ndarray, box: BoxType) -> Optional[np.ndarray]:
        """把检测框转成「整行条带」再裁剪：y 取框范围±15%余量，x 铺满整幅。

        检测框的纵向范围是可靠的（行与行分得开），横向在小字号 +
        低检测分辨率下会切掉尾部字符，故识别阶段一律不信横向框。
        """
        h, w = img.shape[:2]
        y0 = float(np.min(box[:, 1]))
        y1 = float(np.max(box[:, 1]))
        pad = (y1 - y0) * 0.15 + 2.0
        y0 = max(0.0, y0 - pad)
        y1 = min(float(h - 1), y1 + pad)
        if y1 - y0 < 4.0:
            return None
        band = np.array(
            [[0.0, y0], [w - 1.0, y0], [w - 1.0, y1], [0.0, y1]],
            dtype=np.float32,
        )
        return self._crop(img, band)

    # ------------------------------------------------------------------ 检测
    def _detect(self, img: np.ndarray, *, precise: bool = False) -> List[BoxType]:
        """文本检测：先用快速档尺寸；一个框都没检到则回退精度档重跑。

        precise=True 时直接用精度档（小字号误读的场景由上层校验触发重试）。
        """
        self.fallback_used = False
        if not precise and self.det_fast_side and self.det_fast_side < self.det_limit_side:
            boxes = self._detect_at(img, self.det_fast_side)
            self.last_det_side = self.det_fast_side
            if boxes:
                return boxes
            # 快速档漏检 → 用精度档兜底（代价是一次慢检测，但不会漏结果）
            self.fallback_used = True
            boxes = self._detect_at(img, self.det_limit_side)
            self.last_det_side = self.det_limit_side
            return boxes
        boxes = self._detect_at(img, self.det_limit_side)
        self.last_det_side = self.det_limit_side
        return boxes

    def _detect_at(self, img: np.ndarray, limit_side: int) -> List[BoxType]:
        sess = self._sessions["det"]
        inp = sess.get_inputs()[0]
        h0, w0 = img.shape[:2]
        resize_h, resize_w = _det_resize(h0, w0, limit_side)
        ratio = h0 / float(resize_h)

        resized = cv2.resize(img, (resize_w, resize_h))
        x = self._norm_det(resized)
        out = sess.run(None, {inp.name: x})[0]
        prob = out[0, 0] if out.ndim == 4 else out[0]
        return self._boxes_from_prob(prob, ratio, h0, w0)

    @staticmethod
    def _norm_det(img: np.ndarray) -> np.ndarray:
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        rgb = (rgb - mean) / std
        return np.transpose(rgb, (2, 0, 1))[None].astype(np.float32)

    def _boxes_from_prob(
        self, prob: np.ndarray, ratio: float, orig_h: int, orig_w: int
    ) -> List[BoxType]:
        bitmap = (prob > self.det_thresh).astype(np.uint8) * 255
        contours, _ = cv2.findContours(bitmap, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes: List[BoxType] = []
        for contour in contours[:1000]:
            if len(contour) < 4:
                continue
            rect = cv2.minAreaRect(contour)
            box = cv2.boxPoints(rect).astype(np.float32)
            if _box_area(box) < 4:
                continue
            if _box_score(prob, box) < self.box_thresh:
                continue
            expanded = _unclip(box, self.unclip_ratio)
            if expanded is None:
                continue
            r = cv2.minAreaRect(expanded.astype(np.float32))
            final = _order_points(cv2.boxPoints(r).astype(np.float32))
            final[:, 0] = np.clip(final[:, 0] * ratio, 0, orig_w - 1)
            final[:, 1] = np.clip(final[:, 1] * ratio, 0, orig_h - 1)
            if _box_area(final) < 16:
                continue
            boxes.append(final)
        return boxes

    # ------------------------------------------------------------------ 方向分类
    def _maybe_rotate(self, crop: np.ndarray) -> np.ndarray:
        sess = self._sessions.get("cls")
        if sess is None:
            return crop
        try:
            h, w = crop.shape[:2]
            if h == 0 or w == 0:
                return crop
            img = cv2.resize(crop, (192, 48))
            x = img.astype(np.float32) / 255.0
            x = (x - 0.5) / 0.5
            x = np.transpose(x, (2, 0, 1))[None].astype(np.float32)
            out = sess.run(None, {sess.get_inputs()[0].name: x})[0]
            if out.ndim == 2 and out.shape[1] >= 2:
                idx = int(np.argmax(out[0]))
                if idx == 1 and float(_softmax(out[0])[1]) > 0.9:
                    return cv2.rotate(crop, cv2.ROTATE_180)
        except Exception:
            return crop
        return crop

    # ------------------------------------------------------------------ 识别
    def _recognize_batch(
        self, imgs: Sequence[np.ndarray]
    ) -> List[Tuple[str, float, List[float]]]:
        sess = self._sessions["rec"]
        inp = sess.get_inputs()[0]

        ratios = []
        for im in imgs:
            h, w = im.shape[:2]
            ratios.append(w / float(h) if h else 1.0)
        max_wh_ratio = max(ratios) if ratios else 1.0
        max_wh_ratio = max(max_wh_ratio, 1.0)

        out: List[Tuple[str, float, List[float]]] = []
        batch_size = 8
        for start in range(0, len(imgs), batch_size):
            chunk = imgs[start: start + batch_size]
            tensors = [self._norm_rec(im, max_wh_ratio) for im in chunk]
            max_w = max(t.shape[2] for t in tensors)
            padded = []
            for t in tensors:
                if t.shape[2] < max_w:
                    pad = np.zeros((t.shape[0], t.shape[1], max_w - t.shape[2]), dtype=np.float32)
                    t = np.concatenate([t, pad], axis=2)
                padded.append(t)
            batch = np.stack(padded, axis=0).astype(np.float32)
            preds = sess.run(None, {inp.name: batch})[0]
            for i in range(batch.shape[0]):
                out.append(self._ctc_decode(preds[i]))
        return out

    def _norm_rec(self, img: np.ndarray, max_wh_ratio: float) -> np.ndarray:
        h = self.rec_height
        ratio = img.shape[1] / float(img.shape[0]) if img.shape[0] else 1.0
        max_ratio = max(max_wh_ratio, ratio)
        w = int(math.ceil(h * max_ratio))
        w = min(max(w, 8), 2000)
        resized = cv2.resize(img, (w, h))
        x = resized.astype(np.float32) / 255.0
        x = (x - 0.5) / 0.5
        return np.transpose(x, (2, 0, 1))

    def _ctc_decode(self, pred: np.ndarray) -> Tuple[str, float, List[float]]:
        """CTC 贪心解码。返回 (文本, 平均置信度, 逐字符置信度)。

        逐字符置信度与文本严格对齐——坐标数字里若某个字符「读得勉强」
        （比如小字号下 130,72 的尾数 2 被吞或认成别的），上层据此触发
        精确重识别，而不是拿一个看着完整实则可疑的结果直接打点。
        """
        # pred: (T, C)。该模型输出已内置 softmax（每行和为 1），无需重复归一化。
        probs = pred if _is_probability(pred) else _softmax(pred)
        idx = pred.argmax(axis=1)
        chars: List[str] = []
        confs: List[float] = []
        prev = -1
        for t, i in enumerate(idx):
            i = int(i)
            if i != 0 and i != prev:
                ch = self._index_to_char(i)
                if ch:
                    chars.append(ch)
                    confs.append(float(probs[t, i]))
            prev = i
        text = "".join(chars)
        score = float(np.mean(confs)) if confs else 0.0
        return text, score, confs

    def _index_to_char(self, i: int) -> str:
        # index 0 = CTC blank；1..len(dict) = 字典字符；末尾为空格
        n = len(self._chars)
        if 1 <= i <= n:
            return self._chars[i - 1]
        if i == n + 1:
            return " "
        return ""

    # ------------------------------------------------------------------ 裁剪
    @staticmethod
    def _crop(img: np.ndarray, box: BoxType) -> Optional[np.ndarray]:
        box = _order_points(box)
        w = int(max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[2] - box[3])))
        h = int(max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2])))
        if w <= 0 or h <= 0:
            return None
        dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
        m = cv2.getPerspectiveTransform(box.astype(np.float32), dst)
        return cv2.warpPerspective(img, m, (w, h))


# ---------------------------------------------------------------------- 工具
def _det_resize(h: int, w: int, limit_side: int) -> Tuple[int, int]:
    """保持比例缩放到 32 的倍数，长边不超过 limit_side。"""
    ratio = 1.0
    if max(h, w) > limit_side:
        ratio = limit_side / float(max(h, w))
    rh = max(32, int(round(h * ratio / 32)) * 32)
    rw = max(32, int(round(w * ratio / 32)) * 32)
    return rh, rw


def _order_points(pts: np.ndarray) -> BoxType:
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).reshape(-1)
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(diff)]
    bl = pts[np.argmax(diff)]
    return np.array([tl, tr, br, bl], dtype=np.float32)


def _box_area(box: np.ndarray) -> float:
    return float(abs(cv2.contourArea(box.astype(np.float32))))


def _box_score(prob: np.ndarray, box: np.ndarray) -> float:
    h, w = prob.shape[:2]
    b = box.copy().astype(np.float32)
    xmin = int(np.clip(np.floor(b[:, 0].min()), 0, w - 1))
    xmax = int(np.clip(np.ceil(b[:, 0].max()), 0, w - 1))
    ymin = int(np.clip(np.floor(b[:, 1].min()), 0, h - 1))
    ymax = int(np.clip(np.ceil(b[:, 1].max()), 0, h - 1))
    if xmax <= xmin or ymax <= ymin:
        return 0.0
    mask = np.zeros((ymax - ymin + 1, xmax - xmin + 1), dtype=np.uint8)
    b[:, 0] -= xmin
    b[:, 1] -= ymin
    cv2.fillPoly(mask, [b.astype(np.int32)], 1)
    return float(cv2.mean(prob[ymin: ymax + 1, xmin: xmax + 1], mask)[0])


def _unclip(box: np.ndarray, ratio: float) -> Optional[np.ndarray]:
    import pyclipper

    area = _box_area(box)
    length = cv2.arcLength(box.astype(np.float32), True)
    if length < 1e-6:
        return None
    distance = area * ratio / length
    offset = pyclipper.PyclipperOffset()
    offset.AddPath(box.astype(np.float64).tolist(), pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
    expanded = offset.Execute(distance)
    if not expanded:
        return None
    return np.array(expanded[0], dtype=np.float32)


def _softmax(x: np.ndarray) -> np.ndarray:
    x = x - np.max(x, axis=-1, keepdims=True)
    e = np.exp(x)
    return e / np.sum(e, axis=-1, keepdims=True)


def _is_probability(x: np.ndarray) -> bool:
    """判断输出是否已是概率分布（模型内置 softmax 的情形）。"""
    try:
        if x.min() < -1e-6:
            return False
        return bool(np.allclose(x.sum(axis=-1), 1.0, atol=0.02))
    except Exception:
        return False


def _min_x(box: np.ndarray) -> float:
    return float(np.min(box[:, 0]))


def _min_y(box: np.ndarray) -> float:
    return float(np.min(box[:, 1]))
