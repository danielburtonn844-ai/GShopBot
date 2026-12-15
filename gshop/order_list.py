"""买家和管理端共用的订单列表展示，不读取数据库。"""
from __future__ import annotations

from .db.base import ORDER_STATUS, escape_html
from .db.mixins.order import OrderSummary
from .pagination import page_buttons, parse_page

PAGE_SIZE = 15


def parse_callback(data: str) -> tuple[str, int]:
    """兼容旧菜单、状态按钮和新格式 m:ofl:状态:页码 / a:of:状态:页码。"""
    parts = data.split(":", 3)
    status = parts[2] if len(parts) > 2 else "all"
    page = parse_page(parts[3]) if len(parts) > 3 else 0
    return status, page


def order_rows(
    orders: list[OrderSummary], detail: str, *, show_buyer: bool = False,
) -> tuple[list[str], list[list[tuple[str, str]]]]:
    """生成本页正文与详情入口。只有管理端的全店订单列表需要显示买家。"""
    lines = []
    buttons = []
    for order in orders:
        mark = "📦 " if order.stock_item_id else ""
        name = " ".join((order.product_name or "").split())
        if len(name) > 64:
            name = name[:63] + "…"
        buyer = f" @{escape_html(order.username or '-')}" if show_buyer else ""
        state = ORDER_STATUS.get(order.status, order.status)
        lines.append(f"{state} {mark}<code>{escape_html(order.id)}</code> {escape_html(name)}{buyer}")
        buttons.append([(f"📄 {order.id}", f"{detail}:{order.id}")])
    if not orders:
        lines.append("暂无订单")
    return lines, buttons


def controls(prefix: str, status: str | None, page: int, has_next: bool) -> list[list[tuple[str, str]]]:
    """翻页保留筛选状态。切换状态则回到该状态首页。"""
    buttons = []
    if nav := page_buttons(f"{prefix}:{status or 'all'}", page, has_next):
        buttons.append(nav)
    for keys in (("pending", "processing"), ("completed", "refunded"), ("cancelled", "all")):
        buttons.append([(ORDER_STATUS.get(key, "🔵 全部"), f"{prefix}:{key}") for key in keys])
    return buttons
