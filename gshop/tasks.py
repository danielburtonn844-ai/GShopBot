"""后台任务注册表（v2.7.1）。

问题：旧代码 13 处 `asyncio.create_task(...)` 全部不保存引用。事件循环只持
弱引用，任务对象随时可能被 GC 回收，回收时还会抛 `Task was destroyed but it is
pending!`，导致“图册防抖提交”“派单通知”“群发”这类后台动作静默丢失。

做法：统一走 `spawn()` 拿到引用，放进模块级 set 持留，任务结束后从 set 移除。
退出时 `drain()` 等待在跑的任务完成，避免关进程时任务被斩。
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

# 持留引用：模块级 set 存活到进程结束，任务不会被 GC
_PENDING: set[asyncio.Task] = set()


def spawn(coro: Coroutine[Any, Any, Any], *, name: str = "") -> asyncio.Task:
    """把协程排入事件循环并持留引用，返回 Task。"""
    task = asyncio.get_running_loop().create_task(coro)
    if name:
        try:
            task.set_name(name)
        except AttributeError:
            pass
    _PENDING.add(task)
    task.add_done_callback(_on_done)
    return task


def _on_done(task: asyncio.Task) -> None:
    _PENDING.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "后台任务 %s 异常退出: %s: %s",
            task.get_name(),
            type(exc).__name__,
            exc,
        )


def pending_count() -> int:
    """当前持留中的任务数（自检/测试用）。"""
    return len(_PENDING)


async def drain(timeout: float = 10.0) -> None:
    """在同一个截止时间内等待后台任务，包括等待期间新派生的广播。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while _PENDING:
        remaining = deadline - loop.time()
        if remaining <= 0:
            unfinished = [task for task in _PENDING if not task.done()]
            if unfinished:
                logger.warning("后台任务 drain 超时，取消 %d 个未完成任务", len(unfinished))
                for task in unfinished:
                    task.cancel()
            await asyncio.gather(*_PENDING, return_exceptions=True)
            return
        await asyncio.wait(tuple(_PENDING), timeout=remaining)
