"""列表通用翻页逻辑。页码从 0 开始，按钮只携带短前缀和目标页。"""
from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def parse_page(value: str | int) -> int:
    """兼容没有页码的旧按钮，避免超出 SQLite 的 OFFSET 整数范围。"""
    try:
        page = int(value)
    except (ValueError, TypeError):
        return 0
    return page if 0 <= page <= 2**31 - 1 else 0


def page_window(items: list[T], size: int) -> tuple[list[T], bool]:
    """请求 size + 1 条，用最后一条判断是否还有下一页。"""
    return items[:size], len(items) > size


def paged_items(fetch: Callable[[int, int], list[T]], page: int, size: int) -> tuple[list[T], int, bool]:
    """调用 fetch(limit, offset)，返回本页条目、实际页码和是否有下一页。

    订单状态变化等原因可能使旧按钮指向的页消失，此时回到首页。
    """
    page = parse_page(page)
    rows = fetch(size + 1, page * size)
    if page and not rows:
        page = 0
        rows = fetch(size + 1, 0)
    items, has_next = page_window(rows, size)
    return items, page, has_next


def page_buttons(prefix: str, page: int, has_next: bool) -> list[tuple[str, str]]:
    buttons = []
    if page > 0:
        buttons.append(("⬅️ 上一页", f"{prefix}:{page - 1}"))
    if has_next:
        buttons.append(("下一页 ➡️", f"{prefix}:{page + 1}"))
    return buttons
