# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：**绿色文件夹版**（onedir，启动快）。

摆符助手（摆临时符单独抽离版）：OCR 模型与图标随包分发（datas → _internal/assets），
运行时通过 sys._MEIPASS 定位（见 src/paths.py resource_dir）。

用法：
    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm CharmToolbox.spec

产物：dist\\摆符助手\\ （整个文件夹拷走即可用；build.bat 会再压成 zip）
"""
from pathlib import Path

ROOT = Path(SPECPATH)  # spec 文件所在目录

# ---- 体积裁剪：这些文件运行时用不到，剔除可显著缩小体积 ----
PRUNE_BINARIES = (
    "opengl32sw.dll",          # 软件 OpenGL 回退（本项目用光栅渲染）
    "opencv_videoio_ffmpeg",   # cv2 的视频编解码，识别流程用不到
    "Qt6Quick", "Qt6Qml",      # 不使用 QML / Quick
    "Qt6Pdf",                  # 不使用 PDF
)

a = Analysis(
    # 入口是 boot.py 而不是 main.py：boot 只依赖标准库，能在 import PySide6
    # 之前就装上崩溃取证（logs/boot.log + MessageBox）。windowed 版没有控制台，
    # 少了这一层，任何启动期异常都是「双击没反应」。
    [str(ROOT / "src" / "boot.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[(str(ROOT / "assets"), "assets")],   # 随包分发图标 + OCR 模型 + 临时符参考图
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32",
                   "ocr_worker", "main", "scene_geom"],  # main：入口改 boot.py 后由它 import
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PIL", "tkinter", "unittest", "pydoc", "doctest",
        "onnxruntime.transformers", "onnxruntime.quantization", "onnxruntime.tools",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
        "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
        "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtQuick3D",
    ],
    noarchive=False,
    optimize=0,
)

APP_NAME = "摆符助手"


def _keep(name: str) -> bool:
    low = name.replace("\\", "/").lower()
    if any(p.lower() in low for p in PRUNE_BINARIES):
        return False
    if low.endswith(".qm") and "/translations/" in low:   # Qt 翻译文件
        return False
    return True


a.binaries = [b for b in a.binaries if _keep(b[0])]
a.datas = [d for d in a.datas if _keep(d[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
