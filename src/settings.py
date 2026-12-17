"""配置读写：JSON 持久化，缺失字段自动补默认值。

摆符助手只保留「摆临时符」这一个功能需要的配置键；老「开心的工具箱」的
config.json 可以直接拷过来用（多出来的键会原样保留，不认识的键不读）。
"""
from __future__ import annotations

import copy
import json
from typing import Any, Dict

from paths import config_path

DEFAULT_CONFIG: Dict[str, Any] = {
    # 界面主题：light=米白（默认）/ dark=夜晚深色 / azure=水彩晴蓝（渐变）
    "theme": "light",
    # 关闭主界面：ask=每次询问 / exit=退出 / tray=托底到托盘
    "on_close": "ask",
    # 启动即请求管理员权限（默认开）：游戏客户端以管理员运行，UIPI 会静默
    # 拦掉低权限进程的鼠标钩子与点击注入——不提权就是「录不到 / 点了没反应」。
    "request_admin": True,
    "debug": False,
    # 全局热键：录制开始/结束、重播上一次、回放中紧急停止（F11）
    "macro_hotkey_record": "ctrl+r",
    "macro_hotkey_play": "ctrl+p",
    "macro_hotkey_stop": "f11",
    # 单轮时长上限（毫秒）：4 列 × 5 行所有格子共用；每一格按自己的点击数
    # 自动反算倍速，整轮播完不超过这个数（可调 80~200，默认 120）。
    "macro_round_target_ms": 120,
    # 游戏窗口指纹（exe + 窗口类 + 标题 + 尺寸）。None = 自动识别游戏窗口。
    "game_window": None,
    # 已执行的配置迁移 id 列表（见 MIGRATIONS）。
    "migrations": [],
}


# --------------------------------------------------------------- 配置迁移
MIGRATIONS: Dict[str, tuple] = {
    # id: (配置键, 旧值, 新值)。只在「当前值确实等于旧值」时才改，
    # 用户自己设过的其它值不动。
    "macro_stop_f10_to_f11": ("macro_hotkey_stop", "f10", "f11"),
}


def _migration_matches(cur: Any, old: Any) -> bool:
    if isinstance(cur, str) and isinstance(old, str):
        return cur.strip().lower() == old.strip().lower()
    if isinstance(old, bool) or isinstance(cur, bool):
        return cur is old
    if isinstance(old, (int, float)) and isinstance(cur, (int, float)):
        return float(cur) == float(old)
    return cur == old


def _apply_migrations(cfg: Dict[str, Any]) -> bool:
    done = cfg.get("migrations")
    if not isinstance(done, list):
        done = []
    changed = False
    for mid, (key, old, new) in MIGRATIONS.items():
        if mid in done:
            continue
        cur = cfg.get(key)
        if _migration_matches(cur, old):
            cfg[key] = new
        done.append(mid)
        changed = True
    if changed:
        cfg["migrations"] = done
    return changed


def load_config() -> Dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    p = config_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _deep_merge(cfg, data)
        except Exception:
            pass
    if p.exists() and _apply_migrations(cfg):
        save_config(cfg)
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    p = config_path()
    try:
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> None:
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
