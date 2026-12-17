"""屏幕截图与区域框选。

- 框选：为每块屏幕创建全屏半透明遮罩，拖拽选择矩形，Esc 取消。
- 截图：按持久化的逻辑区域截取，返回 BGR ndarray。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Sequence

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget


# ---------------------------------------------------------------------- 图像转换
def qimage_to_bgr(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format_RGB888)
    w, h = img.width(), img.height()
    bpl = img.bytesPerLine()
    ptr = img.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    rgb = arr[:, : w * 3].reshape(h, w, 3)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def pixmap_to_bgr(pix: QPixmap) -> np.ndarray:
    return qimage_to_bgr(pix.toImage())


def grab_region(region: Dict[str, Any]) -> Optional[np.ndarray]:
    """按持久化区域截屏，返回 BGR 数组。"""
    app = QGuiApplication.instance()
    if app is None:
        return None
    screens = app.screens()
    idx = int(region.get("screen", 0))
    screen = screens[idx] if 0 <= idx < len(screens) else app.primaryScreen()
    if screen is None:
        return None

    g = screen.geometry()
    x = int(region["x"]) - g.x()
    y = int(region["y"]) - g.y()
    w = int(region["w"])
    h = int(region["h"])
    if w <= 0 or h <= 0:
        return None
    pix = screen.grabWindow(0, x, y, w, h)
    if pix.isNull():
        return None
    return pixmap_to_bgr(pix)


def dpr_for_window(hwnd: int) -> float:
    """该窗口所在显示器的缩放比（GetDpiForWindow / 96）。

    `GetWindowRect`/`GetClientRect` 给的是**物理像素**，Qt 的 `grabWindow`
    收的是**逻辑像素**，150% 缩放下必须除以 1.5 才对得上（本机实测 dpr=1.5）。
    取不到 DPI 时退回主屏的 `devicePixelRatio`。

    与 `rush_page.RushPage._dpr_for_window` 同一套口径（那边是类内静态方法，
    这里做成模块级公共函数，供按键模拟页的摊位计数识别复用）。
    """
    try:
        import ctypes
        from ctypes import wintypes as wt

        dpi = int(ctypes.windll.user32.GetDpiForWindow(wt.HWND(int(hwnd))))
        if dpi > 0:
            return dpi / 96.0
    except Exception:                           # noqa: BLE001
        pass
    screen = QGuiApplication.primaryScreen()
    return float(screen.devicePixelRatio() or 1.0) if screen else 1.0


def grab_physical_rect(
    rect: Sequence[int], dpr: float = 1.0
) -> Optional[QPixmap]:
    """按**物理像素**屏幕矩形抓图（窗口外框就是物理像素，来自 GetWindowRect）。

    为什么需要换算：Qt 的 grabWindow 收的是**逻辑像素**，进程又是每显示器
    DPI 感知的，150% 缩放下两者差 1.5 倍，直接拿物理值去抓会截到错位的区域。
    所以这里除以 dpr，并夹到屏幕范围内（最大化窗口的 GetWindowRect 会比屏幕
    大出几像素的隐形边框）。

    最后做一次尺寸自检：换算后抓出来的尺寸和预期差太多（混合缩放的多屏等
    少见的组合）就返回 None，让调用方退回整屏截图——宁可截大一点，
    也不要把一小块错位的画面当成游戏窗口存下来。
    """
    app = QGuiApplication.instance()
    if app is None or not rect:
        return None
    try:
        x0, y0, x1, y1 = (int(v) for v in rect)
    except (TypeError, ValueError):
        return None
    d = float(dpr or 1.0)
    if d <= 0:
        d = 1.0
    lw, lh = (x1 - x0) / d, (y1 - y0) / d
    if lw < 8 or lh < 8:
        return None
    lx, ly = x0 / d, y0 / d
    screen = app.screenAt(QPoint(int(lx + lw / 2), int(ly + lh / 2))) or app.primaryScreen()
    if screen is None:
        return None
    g = screen.geometry()
    r = QRect(
        int(round(lx - g.x())), int(round(ly - g.y())),
        int(round(lw)), int(round(lh)),
    ).intersected(QRect(0, 0, g.width(), g.height()))
    if r.width() < 8 or r.height() < 8:
        return None
    pix = screen.grabWindow(0, r.x(), r.y(), r.width(), r.height())
    if pix.isNull():
        return None
    want_w = r.width() * d
    if abs(pix.width() - want_w) > max(8.0, want_w * 0.05):
        return None          # DPI 换算对不上，交给调用方退回整屏
    return pix


def grab_window_client(
    hwnd: int, rel_rect: Optional[Sequence[int]] = None
) -> Optional[np.ndarray]:
    """用 PrintWindow 抓**客户区**（窗口被遮挡、不在前台也能抓）。

    这就是「像 OBS 那样窗口捕捉」：不截屏幕，而是让窗口自己把画面画进我们给的
    位图（`PrintWindow` + `PW_RENDERFULLCONTENT=2`）。实测同权限的 Chromium 窗口
    （WorkBuddy 自己、Chrome）在这个进程里能抓出非黑图；游戏窗口因为**以管理员
    运行**，受限权限进程抓出来是全黑（UIPI 拦截，`PrintWindow` 直接返回 0）——
    所以这条路径必须在**已提权的工具箱**里跑，抓不到时调用方要退回截屏。

    `rel_rect` 是**客户区相对**的物理像素框 (x0, y0, x1, y1)；None = 整个客户区。
    返回 BGR ndarray；抓不到（或被拦）返回 None。
    """
    if not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes as wt

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        # 64 位下句柄是 8 字节，ctypes 默认按 c_int 解释会把高位截掉 —— 必须逐个
        # 声明 restype/argtypes，否则 CreateDIBSection 拿回来的是个残缺句柄，
        # PrintWindow 会一直失败（这条踩过一次）。
        user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        user32.GetClientRect.restype = wt.BOOL
        user32.GetDC.argtypes = [wt.HWND]
        user32.GetDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [wt.HWND, ctypes.c_void_p]
        user32.PrintWindow.argtypes = [wt.HWND, ctypes.c_void_p, wt.UINT]
        user32.PrintWindow.restype = wt.BOOL
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
            ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
        ]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = wt.BOOL
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        gdi32.DeleteDC.restype = wt.BOOL

        rc = wt.RECT()
        if not user32.GetClientRect(wt.HWND(int(hwnd)), ctypes.byref(rc)):
            return None
        cw, ch = int(rc.right), int(rc.bottom)
        if cw < 64 or ch < 64:
            return None

        class _BMIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
            ]

        class _BMI(ctypes.Structure):
            _fields_ = [("bmiHeader", _BMIH), ("bmiColors", wt.DWORD * 3)]

        bmi = _BMI()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BMIH)
        bmi.bmiHeader.biWidth = cw
        bmi.bmiHeader.biHeight = -ch          # 负数 = 自上而下，省一次翻转
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0       # BI_RGB

        hdc_screen = user32.GetDC(None)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bits = ctypes.c_void_p()
        # DIB section：让位图内存直接可读，省掉 GetDIBits 的一次全图拷贝
        hbmp = gdi32.CreateDIBSection(
            hdc_screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
        )
        if not hbmp or not bits:
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)
            return None
        old = gdi32.SelectObject(hdc_mem, hbmp)
        ok = user32.PrintWindow(wt.HWND(int(hwnd)), hdc_mem, 2)
        # 必须**先读内存、后删位图**：DIB section 的内存归位图所有，DeleteObject
        # 之后那块地址就失效了（先删后读会 access violation，实测踩过）。
        frame = None
        if ok:
            arr = np.frombuffer(
                ctypes.string_at(bits, cw * ch * 4), dtype=np.uint8
            ).reshape(ch, cw, 4)
            frame = cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)
        if frame is None:
            return None
        if float(frame.max()) < 8:            # 全黑 = 被拦 / 没画出来，别当有效帧
            return None
        # PrintWindow 一次要把整个窗口重画一遍（实测 1706×1018 约 25ms），而一轮
        # 识别往往要抓好几块（道具格 / 探针 / 道具名）。缓存整帧 60ms，后续几块
        # 直接从这一帧里切 —— 别每块都重画一次窗。
        _WIN_CACHE.update(hwnd=int(hwnd), at=time.monotonic(), frame=frame)
        return _crop_frame(frame, rel_rect)
    except Exception as e:                    # noqa: BLE001
        global _window_grab_error
        _window_grab_error = "%s: %s" % (type(e).__name__, e)
        return None


# 整窗抓图缓存：{(hwnd, at, frame)}
_WIN_CACHE: Dict[str, Any] = {"hwnd": 0, "at": 0.0, "frame": None}
# 缓存有效期：够覆盖「一轮识别里的几次抓图」，又不至于拿到两帧前的旧画面
WIN_CACHE_S = 0.06


def _crop_frame(frame: np.ndarray, rel_rect: Optional[Sequence[int]]):
    if frame is None:
        return None
    if rel_rect is None:
        return np.ascontiguousarray(frame)
    ch, cw = frame.shape[:2]
    try:
        x0, y0, x1, y1 = (int(v) for v in rel_rect)
    except (TypeError, ValueError):
        return None
    x0 = max(0, min(cw - 8, x0))
    y0 = max(0, min(ch - 8, y0))
    x1 = max(x0 + 8, min(cw, x1))
    y1 = max(y0 + 8, min(ch, y1))
    return np.ascontiguousarray(frame[y0:y1, x0:x1])


def cached_window_frame(hwnd: int):
    """拿缓存里的整窗帧（没过期就复用，否则重新 PrintWindow 一次）。"""
    now = time.monotonic()
    if (
        _WIN_CACHE["frame"] is not None
        and _WIN_CACHE["hwnd"] == int(hwnd or 0)
        and now - _WIN_CACHE["at"] < WIN_CACHE_S
    ):
        return _WIN_CACHE["frame"]
    return grab_window_client(hwnd)


# 最近一次窗口捕捉失败的原因（`grab_window_client` 内部填，诊断用）
_window_grab_error = ""


def window_grab_error() -> str:
    """最近一次窗口捕捉失败的原因（空 = 没出过错）。"""
    return str(_window_grab_error or "")


def grab_window_rect(
    hwnd: Optional[int],
    rel_rect: Optional[Sequence[int]] = None,
    abs_rect: Optional[Sequence[int]] = None,
    dpr: float = 1.0,
) -> Optional[np.ndarray]:
    """优先「窗口捕捉」（PrintWindow），抓不到再退回截屏。→ BGR 或 None。

    所有需要看游戏画面的功能都该走这里：游戏被别的窗口挡住、主窗口没最小化、
    用户切去别的程序，只要窗口还在，PrintWindow 这条就能拿到画面。
    """
    if hwnd:
        frame = cached_window_frame(hwnd)
        if frame is not None:
            return _crop_frame(frame, rel_rect)
    if abs_rect:
        pix = grab_physical_rect(abs_rect, dpr)
        if pix is not None and not pix.isNull():
            return pixmap_to_bgr(pix)
    return None


def is_blank_image(img: QImage, step: int = 8, thresh: int = 8) -> bool:
    """整幅几乎是全黑 → True（抽样，几十微秒）。

    为什么要判：截屏拿到的可能是「窗口被遮挡 / 最小化 / 跨权限抓不到」的黑图，
    这种图存下来既没信息量、又会把留档目录淹掉（2026-11-09 用户报障
    「怎么那么多黑色的图片」）。判据只看**最亮像素**，不猜内容——
    真正的游戏画面即便夜景也有高光，不会整幅压在 8/255 以下。
    """
    if img is None or img.isNull():
        return True
    rgb = img.convertToFormat(QImage.Format_RGB888)
    w, h = rgb.width(), rgb.height()
    if w < 1 or h < 1:
        return True
    bpl = rgb.bytesPerLine()
    arr = np.frombuffer(rgb.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    rows = arr[:: max(1, step), : w * 3]
    sample = rows.reshape(rows.shape[0], w, 3)[:, :: max(1, step), :]
    return bool(sample.max() < int(thresh))


# ---------------------------------------------------------------------- 框选遮罩
class _Overlay(QWidget):
    def __init__(self, screen, screen_idx: int, on_finish: Callable[[Optional[Dict[str, Any]]], None]):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.screen = screen
        self.screen_idx = screen_idx
        self._on_finish = on_finish
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

        self._pix: QPixmap = screen.grabWindow(0)
        self._dpr = self._pix.devicePixelRatio() or 1.0
        self._origin: Optional[QPoint] = None
        self._cur: Optional[QPoint] = None

    # ---- 绘制
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.drawPixmap(0, 0, self._pix)
        p.fillRect(self.rect(), QColor(0, 0, 0, 120))

        r = self._selection_rect()
        if r is not None and r.width() > 0 and r.height() > 0:
            src = QRect(
                int(r.x() * self._dpr),
                int(r.y() * self._dpr),
                int(r.width() * self._dpr),
                int(r.height() * self._dpr),
            )
            p.drawPixmap(r, self._pix, src)
            p.setPen(QPen(QColor("#3B82F6"), 2))
            p.drawRect(r)
            self._draw_hint(p, r)

        p.setPen(QColor("#FFFFFF"))
        p.setFont(QFont("Microsoft YaHei", 12))
        p.drawText(
            QRect(0, 12, self.width(), 30),
            Qt.AlignHCenter | Qt.AlignTop,
            "拖拽选择识别区域（游戏内坐标显示处） · Esc 取消",
        )

    def _draw_hint(self, p: QPainter, r: QRect) -> None:
        text = f"{r.width()} × {r.height()}"
        p.setFont(QFont("Consolas", 10))
        tw = p.fontMetrics().horizontalAdvance(text) + 12
        th = 22
        bx = min(max(r.x(), 0), max(0, self.width() - tw))
        by = r.y() - th - 4
        if by < 0:
            by = r.y() + 4
        p.fillRect(QRect(bx, by, tw, th), QColor(59, 130, 246, 220))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRect(bx, by, tw, th), Qt.AlignCenter, text)

    def _selection_rect(self) -> Optional[QRect]:
        if self._origin is None or self._cur is None:
            return None
        return QRect(self._origin, self._cur).normalized()

    # ---- 事件
    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._origin = e.position().toPoint()
            self._cur = self._origin
            self.update()

    def mouseMoveEvent(self, e) -> None:
        if self._origin is not None:
            self._cur = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.LeftButton:
            return
        r = self._selection_rect()
        if r is None or r.width() < 3 or r.height() < 3:
            self._finish(None)
            return
        g = self.geometry()
        region = {
            "x": g.x() + r.x(),
            "y": g.y() + r.y(),
            "w": r.width(),
            "h": r.height(),
            "screen": self.screen_idx,
            "dpr": float(self._dpr),
        }
        self._finish(region)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self._finish(None)

    def _finish(self, region: Optional[Dict[str, Any]]) -> None:
        cb = self._on_finish
        self._on_finish = lambda *_: None
        self.close()
        self.deleteLater()
        cb(region)


class RegionSelector:
    """管理所有屏幕的框选遮罩。"""

    def __init__(self, on_finish: Callable[[Optional[Dict[str, Any]]], None]):
        self._on_finish = on_finish
        self._windows: List[_Overlay] = []

    def start(self) -> None:
        app = QGuiApplication.instance()
        if app is None:
            self._on_finish(None)
            return
        self._windows = []
        for i, screen in enumerate(app.screens()):
            w = _Overlay(screen, i, self._finished)
            w.show()
            w.raise_()
            w.activateWindow()
            self._windows.append(w)

    def _finished(self, region: Optional[Dict[str, Any]]) -> None:
        for w in self._windows:
            try:
                if not w.isHidden():
                    w.close()
            except Exception:
                pass
        self._windows = []
        self._on_finish(region)
