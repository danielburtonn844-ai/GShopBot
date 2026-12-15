"""商品、搜索和分类统计。"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

from ..base import (
    now_iso,
)
from ..schema import (
    Product,
)
from .conn import ConnAccessMixin

logger = logging.getLogger(__name__)


class ProductMixin(ConnAccessMixin):
    """商品。"""

    def get_product(self, product_id: str, conn: sqlite3.Connection | None = None) -> Product | None:
        with self._maybe_conn(conn) as c:
            row = c.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
            if row:
                return Product.from_dict(dict(row))
            return None

    def save_product(self, product: Product, conn: sqlite3.Connection | None = None) -> None:
        product.updated_at = now_iso()
        d = product.to_dict()
        with self._maybe_conn(conn) as c:
            c.execute("""
                INSERT INTO products (id, name, description, points, kind, stock, limit_per_user, status, is_top, tags, auto_delivery, photo_file_id, category, delivery_mode, commission_pct, created_at, updated_at)
                VALUES (:id, :name, :description, :points, :kind, :stock, :limit_per_user, :status, :is_top, :tags, :auto_delivery, :photo_file_id, :category, :delivery_mode, :commission_pct, :created_at, :updated_at)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    description=excluded.description,
                    points=excluded.points,
                    kind=excluded.kind,
                    stock=excluded.stock,
                    limit_per_user=excluded.limit_per_user,
                    status=excluded.status,
                    is_top=excluded.is_top,
                    tags=excluded.tags,
                    auto_delivery=excluded.auto_delivery,
                    photo_file_id=excluded.photo_file_id,
                    category=excluded.category,
                    delivery_mode=excluded.delivery_mode,
                    commission_pct=excluded.commission_pct,
                    updated_at=excluded.updated_at
            """, d)

    def delete_product(self, product_id: str) -> None:
        conn = self._get_conn()
        try:
            conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
            conn.commit()
        finally:
            conn.close()

    def list_products(
        self,
        kind: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
        category: str | None = None,
        *,
        visible_only: bool = False,
        keyword: str | None = None,
        delivery_mode: str | None = None,
    ) -> list[Product]:
        conn = self._get_conn()
        try:
            query = "SELECT * FROM products WHERE 1=1"
            params: list[Any] = []
            if kind:
                query += " AND kind = ?"
                params.append(kind)
            if visible_only:
                query += " AND status IN ('on', 'sold_out')"
            if status:
                query += " AND status = ?"
                params.append(status)
            if category:
                query += " AND category = ?"
                params.append(category)
            if delivery_mode:
                query += " AND delivery_mode = ?"
                params.append(delivery_mode)
            if keyword is not None:
                query += " AND (name LIKE ? OR description LIKE ? OR category LIKE ?)"
                params.extend([f"%{keyword}%"] * 3)
            query += " ORDER BY is_top DESC, created_at DESC, id DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            rows = conn.execute(query, params).fetchall()
            return [Product.from_dict(dict(r)) for r in rows]
        finally:
            conn.close()

    def search_products(
        self, keyword: str, kind: str | None = None, status: str | None = None, limit: int = 15, offset: int = 0
    ) -> list[Product]:
        """名称、介绍和分类模糊匹配。在售搜索保留可见条件，复用目录的部分索引。"""
        return self.list_products(
            kind=kind, status=status, limit=limit, offset=offset, keyword=keyword, visible_only=status == "on",
        )

    def product_category_counts(self) -> dict[str, int]:
        """管理端统计所有商品和报单，不受列表分页或状态限制。"""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT category, COUNT(*) FROM products WHERE category <> '' GROUP BY category")
            return {row[0]: row[1] for row in rows}
