"""路径解析：兼容源码运行与 PyInstaller 打包后的结构。

- 源码运行：资源在项目根 assets/，配置/日志在项目根
- 绿色文件夹(onedir)：资源在 exe 同目录 assets/
- 单文件(onefile)：资源被解包到 sys._MEIPASS/assets/，
  而**配置与日志仍写在 exe 所在目录**（不会随临时目录丢失）
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def app_dir() -> Path:
    """程序根目录（可写：config.json / logs / exports 都放这里）。

    - 源码运行：项目根（src 的上一级）
    - 打包运行：exe 所在目录
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """只读资源根目录。

    单文件打包时 PyInstaller 会把随包数据解到临时目录并写入 sys._MEIPASS；
    这种情况优先用它，否则与 app_dir() 相同。
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return app_dir()


def assets_dir() -> Path:
    """随程序分发的只读资源目录（OCR 模型、地图）。"""
    return resource_dir() / "assets"


def ocr_dir() -> Path:
    return assets_dir() / "ocr"


def maps_dir() -> Path:
    return assets_dir() / "maps"


def config_path() -> Path:
    return app_dir() / "config.json"


def log_dir() -> Path:
    d = app_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d
