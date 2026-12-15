"""经营报表查询。管理首页只读取展示字段，财务页再汇总历史数据。"""
from __future__ import annotations

from datetime import date, timedelta

from .conn import ConnAccessMixin

# 同一份报表在一个 SQLite 读快照中计算。子查询各自走对应的索引。
_STOCK = """
    (SELECT COUNT(*) FROM stock_items WHERE status = 'available') AS available,
    (SELECT COUNT(*) FROM stock_items WHERE status IN ('sold', 'delivered')) AS sold
"""
_POOL_COUNT = "(SELECT COUNT(*) FROM products WHERE delivery_mode = 'pool') AS pool_products"
_OVERVIEW = f"""
    {_STOCK},
    (SELECT COUNT(*) FROM orders WHERE status = 'pending') AS pending_orders,
    (SELECT COUNT(*) FROM orders WHERE id GLOB :prefix) AS today_orders,
    (SELECT COALESCE(SUM(amount), 0.0) FROM recharges
        WHERE status = 'completed' AND paid_at >= :start AND paid_at < :end) AS today_recharge,
    (SELECT COUNT(*) FROM users) AS total_users,
    (SELECT COUNT(*) FROM users WHERE created_at >= :start AND created_at < :end) AS today_users
"""
_DASHBOARD = f"""
    SELECT {_OVERVIEW},
        (SELECT COUNT(*) FROM orders WHERE status = 'processing') AS processing_orders,
        (SELECT COUNT(*) FROM supply_posts WHERE status = 'pending_review') AS review
"""
_FINANCE = f"""
    SELECT {_OVERVIEW}, {_POOL_COUNT},
        (SELECT COUNT(*) FROM orders) AS total_orders,
        (SELECT COUNT(*) FROM orders WHERE status = 'completed') AS completed_orders,
        (SELECT COALESCE(SUM(points), 0) FROM orders
            WHERE status IN ('completed', 'processing', 'pending')) AS total_spent,
        (SELECT COUNT(*) FROM users WHERE points > 0) AS active_users,
        (SELECT COUNT(*) FROM products) AS total_products,
        (SELECT COUNT(*) FROM products WHERE kind = 'product') AS product_count,
        (SELECT COUNT(*) FROM products WHERE kind = 'report') AS report_count,
        COALESCE(SUM(amount), 0.0) AS total_recharge,
        COALESCE(SUM(points), 0) AS total_points
    FROM recharges WHERE status = 'completed'
"""


class ReportMixin(ConnAccessMixin):
    def stock_pool_stats(self) -> dict[str, int]:
        with self._get_conn() as conn:
            return dict(conn.execute(f"SELECT {_STOCK}, {_POOL_COUNT}").fetchone())

    def shop_stats(self, day: date, *, include_totals: bool) -> dict[str, int | float]:
        """今日订单按单号日期，用户与充值按东八区自然日的左闭右开区间。"""
        params = {
            "prefix": day.strftime("%Y%m%d-*"),
            "start": day.isoformat(),
            "end": (day + timedelta(days=1)).isoformat(),
        }
        with self._get_conn() as conn:
            return dict(conn.execute(_FINANCE if include_totals else _DASHBOARD, params).fetchone())
