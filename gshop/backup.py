"""SQLite 一致性快照。定时备份保留在磁盘，手动下载仅在发送期间保存。"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import BinaryIO

from .db.base import LOCAL_TZ

logger = logging.getLogger(__name__)

# 兼容早期只精确到秒的文件名，保留同一目录中的其他数据库。
_BACKUP_NAME = re.compile(r"shop_\d{8}_\d{6}(?:_\d{3})?\.db")
_snapshot_lock = Lock()


def _copy_verified(source: Path, target: Path) -> None:
    """独立连接读取含 WAL 的一致快照，关闭所有连接后才能发布单文件。"""
    # 只读连接在源文件缺失时抛错，避免创建新库并覆盖有效备份。
    uri = source.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(target)) as out:
        src.backup(out, pages=256)
    with closing(sqlite3.connect(target)) as check:
        result = check.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"备份文件校验失败：{result[0] if result else 'no result'}")


def _next_path(directory: Path) -> Path:
    stamp = datetime.now(LOCAL_TZ)
    while True:
        name = stamp.strftime("%Y%m%d_%H%M%S_%f")[:-3]
        path = directory / f"shop_{name}.db"
        if not path.exists():
            return path
        stamp += timedelta(milliseconds=1)


def has_recent_backup(directory: Path, since: float, until: float) -> bool:
    """查找本轮已经发布的定时快照，忽略临时文件及迁移备份。"""
    if not directory.exists():
        return False
    for path in directory.iterdir():
        if not _BACKUP_NAME.fullmatch(path.name):
            continue
        try:
            if path.is_file() and since <= path.stat().st_mtime <= until:
                return True
        except FileNotFoundError:
            continue
    return False


def backup(source: Path, directory: Path, keep: int) -> Path:
    """同一进程串行备份，在目标文件系统内校验并原子发布，最后轮换。"""
    if keep < 1:
        raise ValueError("至少保留一份备份")
    with _snapshot_lock:
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory, prefix=".staging-") as stage:
            temp = Path(stage) / "snapshot.db"
            _copy_verified(source, temp)
            dest = _next_path(directory)
            temp.replace(dest)

        try:
            prior = (p for p in directory.iterdir() if p != dest and _BACKUP_NAME.fullmatch(p.name) and p.is_file())
            # 为本次发布留一个名额，即使系统时间回拨也保留新快照。
            for old in sorted(prior, reverse=True)[keep - 1 :]:
                if not old.samefile(source):
                    old.unlink()
        except OSError as exc:
            logger.warning("清理旧备份失败：%s", exc)
        return dest


def _download_snapshot(source: Path) -> TemporaryDirectory[str]:
    # 由工作线程管理创建过程，协程取消时不会在复制途中提前删除目录。
    stage = TemporaryDirectory(prefix="gshop-upload-")
    try:
        with _snapshot_lock:
            _copy_verified(source, Path(stage.name) / "snapshot.db")
        return stage
    except BaseException:
        stage.cleanup()
        raise


@asynccontextmanager
async def download(source: Path) -> AsyncIterator[BinaryIO]:
    """上传期间只持有临时快照，释放备份锁；发送失败也关闭文件并清理。"""
    with await asyncio.to_thread(_download_snapshot, source) as stage:
        with open(Path(stage) / "snapshot.db", "rb") as stream:
            yield stream
