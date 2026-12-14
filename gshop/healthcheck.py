"""Docker 进程健康检查。单独运行时只读取心跳文件，不初始化数据库或机器人。"""
from __future__ import annotations

import os
import stat
import time

DEFAULT_HEALTH_FILE = "/tmp/gshop.health"
HEARTBEAT_INTERVAL = 30
MAX_HEARTBEAT_AGE = 3 * HEARTBEAT_INTERVAL


def is_healthy(path: str) -> bool:
    """有效心跳必须是最近三个周期内更新过的非空普通文件。"""
    try:
        info = os.stat(path)
    except OSError:
        return False
    age = time.time() - info.st_mtime
    return stat.S_ISREG(info.st_mode) and info.st_size > 0 and 0 <= age <= MAX_HEARTBEAT_AGE


if __name__ == "__main__":
    raise SystemExit(0 if is_healthy(os.getenv("HEALTH_FILE", DEFAULT_HEALTH_FILE)) else 1)
