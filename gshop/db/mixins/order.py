"""订单（order 领域）。

由 models.py 拆分而来。v2.7.0 起 save_order 改为「差量更新」：

历史缺陷（审计报告 N-P0-1，全仓最严重）：save_order 原本是 INSERT ...
ON CONFLICT(id) DO UPDATE SET 全 28 列的 upsert。任何「读出 Order → await 一下
→ 再 save」的代码都会拿旧快照把这段时间里别人改的所有列覆盖回去，实测造成：

  - 管理员已回单 → 被派单协程整单回滚，回单内容被清空（内容丢失）
  - 接单员刚抢中 → 被重派协程抹掉，grabber_id 归 0（抢单丢失）

v2.8.1 修正（上一版真的还有洞）：v2.7.0 的「只 UPDATE 与数据库不同的列」把
判定基准选错了 —— 拿「库里的当前值」跟「内存里的旧快照」比，只要期间别人改过
这一列，就会被误判成「本流程改过」，于是把旧快照的值写回去。典型：

    流程 A 读出 status=pending
    流程 B 改成 processing 并落库
    流程 A 只改了 note，回来 save
    → 旧实现把 status 写回 pending，B 的处理中状态被覆盖

现在的做法：每个 Order 从库里读出来时记一份 `_baseline` 原始快照，save 时
只写「当前值 != 基线」的列 —— 也就是本对象真正动过的列。没动过的列不进 SQL，
期间被谁改过都不会被覆盖。同时提供 update_order_fields() 做条件更新（CAS），
给派单/抢单/退款这些状态机路径用。
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, NamedTuple

from ..base import (
    now_iso,
)
from ..schema import (
    Order,
)
from .conn import ConnAccessMixin

logger = logging.getLogger(__name__)

# 允许被 update_order_fields 更新的列白名单（防止拼 SQL 时把非法列名带进去）
ORDER_COLUMNS = frozenset({
    "user_id", "username", "product_id", "product_name", "product_kind", "points",
    "status", "priority", "note", "reply_content", "reply_admin_id", "reply_at",
    "locked_by", "stock_item_id", "created_at", "completed_at", "grab_status",
    "grabber_id", "grabber_name", "commission", "grab_at", "deadline",
    "dispatch_chat", "dispatch_msg", "dispatch_count", "last_dispatch_at", "warn_sent",
})


class OrderSummary(NamedTuple):
    """列表用的只读摘要，不加载备注、回单正文及派单详情。"""

    id: str
    product_name: str
    username: str
    status: str
    stock_item_id: int


class OrderMixin(ConnAccessMixin):
    """订单。"""

    def get_order(self, order_id: str, conn: sqlite3.Connection | None = None) -> Order | None:
        with self._maybe_conn(conn) as c:
            row = c.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if row:
                return Order.from_dict(dict(row))
            return None

    def _insert_order(self, order: Order, conn: sqlite3.Connection | None = None) -> None:
        """新建订单：全字段 INSERT（已存在则报错，不允许静默覆盖）。"""
        d = order.to_dict()
        with self._maybe_conn(conn) as c:
            cols = ", ".join(d.keys())
            marks = ", ".join(f":{k}" for k in d)
            c.execute(f"INSERT INTO orders ({cols}) VALUES ({marks})", d)

    def insert_order(self, order: Order, conn: sqlite3.Connection | None = None) -> None:
        self._insert_order(order, conn=conn)

    def update_order_fields(
        self,
        order_id: str,
        conn: sqlite3.Connection | None = None,
        where: str = "",
        where_params: tuple = (),
        **fields: Any,
    ) -> bool:
        """条件更新（CAS）：只写传入的列，可附加 WHERE 前置状态。

        SQL 里只会出现 fields 里给的列名，其余列一律不动。返回是否命中 1 行；
        返回 False 说明 WHERE 条件没满足（例如订单已被别人抢走 / 已终态），
        调用方必须按「本次操作放弃」处理，不得继续写别的字段。
        """
        clean = {k: v for k, v in fields.items() if k in ORDER_COLUMNS}
        if not clean:
            return False
        sets = ", ".join(f"{k} = ?" for k in clean)
        sql = f"UPDATE orders SET {sets} WHERE id = ?"
        params: list[Any] = list(clean.values()) + [order_id]
        if where:
            sql += f" AND ({where})"
            params.extend(where_params)
        with self._maybe_conn(conn) as c:
            cur = c.execute(sql, params)
            return cur.rowcount == 1

    def save_order(self, order: Order, conn: sqlite3.Connection | None = None) -> None:
        """保存订单：不存在则 INSERT，存在则**只更新本对象改过**的列。

        v2.8.1（审计 N-P0-1 真修）：判定依据是对象自带的 `_baseline`（读库时的
        原始快照），不是「与数据库当前值比对」。旧实现把「库里的新值 != 快照里
        的旧值」误判成「本流程改过这一列」，于是把旧快照的值写回去——跨 await
        拿着旧快照回来 save 时照样丢更新，只是触发条件换了。

        现在只写「当前值 != 基线」的列：管理员回单内容、别人的抢单结果、
        派单计数……只要本流程没动过，就不进 SQL，期间被谁改过都不会被覆盖。
        """
        d = order.to_dict()
        with self._maybe_conn(conn) as c:
            row = c.execute("SELECT * FROM orders WHERE id = ?", (order.id,)).fetchone()
            if row is None:
                cols = ", ".join(d.keys())
                marks = ", ".join(f":{k}" for k in d)
                c.execute(f"INSERT INTO orders ({cols}) VALUES ({marks})", d)
                order._baseline = dict(d)
                return
            old = dict(row)
            base = getattr(order, "_baseline", None)
            if base is None:
                # 直接 new 出来的对象没有基线：退回「与库比对」，行为与 v2.7.0 一致。
                changed = {
                    k: v for k, v in d.items()
                    if k != "id" and k in old and old[k] != v
                }
            else:
                changed = {
                    k: v for k, v in d.items()
                    if k != "id" and k in old and base.get(k) != v
                }
            if not changed:
                return
            sets = ", ".join(f"{k} = :{k}" for k in changed)
            changed["id"] = order.id
            c.execute(f"UPDATE orders SET {sets} WHERE id = :id", changed)
            order._baseline = dict(d)

    def search_orders(self, keyword: str, limit: int = 15) -> list[Order]:
        """订单搜索（v2.4.0 管理端）：订单号精确/前缀、用户名模糊、商品名模糊。"""
        conn = self._get_conn()
        try:
            like = f"%{keyword}%"
            rows = conn.execute(
                "SELECT * FROM orders WHERE id LIKE ? OR username LIKE ? OR product_name LIKE ? "
                "ORDER BY created_at DESC LIMIT ?",
                (like, like, like, limit),
            ).fetchall()
            return [Order.from_dict(dict(r)) for r in rows]
        finally:
            conn.close()

    # ---------- 订单 ----------

    def list_orders(
        self,
        user_id: int | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
        grab_status: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
    ) -> list[Order]:
        """保留原有完整订单接口，供需要详情或修改订单的调用方使用。"""
        rows = self._order_rows(
            user_id, status, limit, offset, grab_status=grab_status,
            created_after=created_after, created_before=created_before,
        )
        return [Order.from_dict(dict(r)) for r in rows]

    def list_order_summaries(
        self,
        *,
        user_id: int | None = None,
        status: str | None = None,
        limit: int = 15,
        offset: int = 0,
    ) -> list[OrderSummary]:
        """与完整订单使用同一套筛选和稳定排序，仅读取列表所需字段。"""
        rows = self._order_rows(user_id, status, limit, offset, summary=True)
        return [OrderSummary(*r) for r in rows]

    def _order_rows(
        self,
        user_id: int | None,
        status: str | None,
        limit: int,
        offset: int,
        *,
        summary: bool = False,
        grab_status: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
    ) -> list[sqlite3.Row]:
        conn = self._get_conn()
        try:
            fields = "id, product_name, username, status, stock_item_id" if summary else "*"
            query = f"SELECT {fields} FROM orders WHERE 1=1"
            params: list[Any] = []
            if user_id is not None:
                query += " AND user_id = ?"
                params.append(user_id)
            if status:
                query += " AND status = ?"
                params.append(status)
            if grab_status is not None:
                query += " AND grab_status = ?"
                params.append(grab_status)
            if created_after:
                query += " AND created_at >= ?"
                params.append(created_after)
            if created_before:
                query += " AND created_at <= ?"
                params.append(created_before)
            query += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            return conn.execute(query, params).fetchall()
        finally:
            conn.close()

    def count_orders(self, status: str | None = None) -> int:
        conn = self._get_conn()
        try:
            if status:
                row = conn.execute("SELECT COUNT(*) FROM orders WHERE status = ?", (status,)).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM orders").fetchone()
            return row[0] if row else 0
        finally:
            conn.close()

    def count_orders_by_status(self) -> dict[str, int]:
        """一次 SQL 出全部状态计数（管理端分类统计，不再把全表读进 Python）。"""
        conn = self._get_conn()
        try:
            rows = conn.execute("SELECT status, COUNT(*) FROM orders GROUP BY status").fetchall()
            return {str(r[0] or ""): int(r[1]) for r in rows}
        finally:
            conn.close()

    # ---------- 充值记录 ----------

    def count_user_orders(self, user_id: int) -> int:
        conn = self._get_conn()
        try:
            row = conn.execute("SELECT COUNT(*) FROM orders WHERE user_id = ?", (user_id,)).fetchone()
            return row[0] if row else 0
        finally:
            conn.close()

    def count_user_product_orders(
        self, user_id: int, product_id: str, conn: sqlite3.Connection | None = None
    ) -> int:
        """该用户对某商品的**有效**购买次数，用于限购校验。

        退款/取消的订单不占额度（审计 P2-11：原实现把已退款订单也算进限购额度，
        退款后用户被永久锁死）。
        """
        with self._maybe_conn(conn) as c:
            row = c.execute(
                "SELECT COUNT(*) FROM orders WHERE user_id = ? AND product_id = ?"
                " AND status NOT IN ('cancelled', 'refunded')",
                (user_id, product_id),
            ).fetchone()
            return row[0] if row else 0

    def save_order_notification(self, chat_id: int, message_id: int, order_id: str) -> None:
        conn = self._get_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO order_notifications (chat_id, message_id, order_id, created_at) VALUES (?, ?, ?, ?)",
                (chat_id, message_id, order_id, now_iso()),
            )
            conn.commit()
        finally:
            conn.close()

    def get_order_id_by_notification(self, chat_id: int, message_id: int) -> str | None:
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT order_id FROM order_notifications WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def next_order_seq(self, date_prefix: str, conn: sqlite3.Connection | None = None) -> int:
        """自增订单序号（替代 COUNT(*)+1）。

        原实现按 `COUNT(*) WHERE id LIKE 'YYYYMMDD-%'` 生成序号：订单被任何脚本
        物理删除一次，计数就回退，下一单立刻撞主键；多进程下也会撞号。这里用
        独立的 order_seq 表按日期维护严格递增计数，只增不减。
        """
        with self._maybe_conn(conn) as c:
            c.execute(
                "INSERT INTO order_seq (date, seq) VALUES (?, 0) ON CONFLICT(date) DO NOTHING",
                (date_prefix,),
            )
            c.execute("UPDATE order_seq SET seq = seq + 1 WHERE date = ?", (date_prefix,))
            row = c.execute("SELECT seq FROM order_seq WHERE date = ?", (date_prefix,)).fetchone()
            return int(row[0]) if row else 1

    # ---------- 搜索与统计 ----------
