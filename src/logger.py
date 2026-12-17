"""轻量运行日志：写入 <程序目录>/logs/runtime_YYYY-MM-DD_HH.log（按小时分文件）。

为什么按小时分（2026-11-09 用户要求）：
  * 单文件几万行时排查要在里面翻半天，分小时后直接打开对应小时；
  * 换小时时顺手清掉 7 天前的旧文件，磁盘占用自动封顶。

实测：单行约 73 字节，最忙 1 小时 182 KB（4621 趟抢购），
7 天封顶约 30 MB——不会撑爆磁盘，分文件纯粹为了好查。

日志绝不能影响主流程：**任何异常一律吞掉**（原实现即如此）。
"""
from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Any, Optional

# 保留天数：今天 + 前 6 天
KEEP_DAYS = 7

# 旧版单文件名（v1.7.0 之前一个 runtime.log 追加到底）
_LEGACY_NAME = "runtime.log"
# 新命名：runtime_2026-11-09_23.log
_NAME_RE = re.compile(r"^runtime_(\d{4})-(\d{2})-(\d{2})_(\d{2})\.log$")

_path: Optional[Path] = None   # 当前小时的文件（缓存，跨小时才重算）
_key: str = ""                 # 当前小时的标识 "YYYY-MM-DD HH"


def _dir() -> Path:
    from paths import log_dir

    return log_dir()


def hour_path(when: Optional[datetime.datetime] = None) -> Path:
    """返回 when（缺省现在）所属小时的日志文件路径。不创建文件。"""
    t = when or datetime.datetime.now()
    return _dir() / ("runtime_%s.log" % t.strftime("%Y-%m-%d_%H"))


def _absorb_legacy(now: datetime.datetime) -> None:
    """把旧的单文件 runtime.log 并入新命名，让它跟着按天过期。

    按旧文件的**修改时间**决定它属于哪个小时——这样历史日志仍落在
    正确的时间段里，而不是被塞进当前小时。
    目标文件已存在（那个小时已经写过）时不动旧文件，留给 prune_old()
    按修改时间处理，避免覆盖已有内容。
    """
    legacy = _dir() / _LEGACY_NAME
    try:
        if not legacy.is_file():
            return
        target = hour_path(
            datetime.datetime.fromtimestamp(legacy.stat().st_mtime)
        )
        if not target.exists():
            legacy.rename(target)
    except OSError:
        pass


def prune_old(keep_days: int = KEEP_DAYS, root: Optional[Path] = None) -> int:
    """删除 keep_days 天前的运行日志，返回删除的文件数。

    「keep_days 天」含今天：keep_days=7 时保留今天与之前 6 天。
    文件名能解析出日期的以文件名为准（日志是按时段命名的，比 mtime 可靠），
    否则退回文件修改时间。任何失败静默跳过。
    """
    base = Path(root) if root else _dir()
    keep = max(1, int(keep_days))
    cutoff = datetime.date.today() - datetime.timedelta(days=keep - 1)
    removed = 0
    try:
        files = list(base.glob("runtime*.log"))
    except OSError:
        return 0
    for p in files:
        try:
            m = _NAME_RE.match(p.name)
            if m:
                day = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            else:
                day = datetime.date.fromtimestamp(p.stat().st_mtime)
            if day < cutoff:
                p.unlink()
                removed += 1
        except (OSError, ValueError):
            continue
    return removed


def _file(now: Optional[datetime.datetime] = None) -> Path:
    """当前小时的日志文件；跨小时时切换路径并顺带清理过期文件。

    清理只在**跨小时**触发，不放进每次写入——写入路径要保持廉价。
    """
    global _path, _key
    t = now or datetime.datetime.now()
    key = t.strftime("%Y-%m-%d %H")
    if _path is None or key != _key:
        _absorb_legacy(t)
        _path = hour_path(t)
        _key = key
        prune_old()
    return _path


def current_file() -> Path:
    """当前正在写的日志文件（排障/界面提示用）。"""
    return _file()


def log(*parts: Any) -> None:
    try:
        now = datetime.datetime.now()
        ts = now.strftime("%m-%d %H:%M:%S.%f")[:-3]
        with open(_file(now), "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (ts, " ".join(str(p) for p in parts)))
    except Exception:
        pass
