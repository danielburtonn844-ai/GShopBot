"""用独立临时库测量本地页面渲染、广播用户遍历和 SQL 次数。"""
from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path


def seed(db):
    from gshop.models import LOCAL_TZ

    today = datetime.now(LOCAL_TZ).date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(60)]
    with db.atomic() as c:
        c.executemany("INSERT INTO users(user_id,points,created_at) VALUES (?,?,?)",
                      ((i, i % 10, days[i % 60]) for i in range(1, 10001)))
        c.executemany(
            "INSERT INTO products(id,name,points,delivery_mode,category,created_at) VALUES (?,?,10,'pool',?,?)",
            ((f"P{i:04}", f"测试商品{i}", "小类" if i < 15 else "常规", days[i % 60]) for i in range(1500)),
        )
        c.executemany(
            "INSERT INTO stock_items(product_id,status) VALUES (?,?)",
            ((f"P{i // 20:04}", "available" if i % 4 else "sold") for i in range(30000)),
        )
        c.executemany(
            "INSERT INTO orders(id,user_id,product_name,points,status,created_at,note) VALUES (?,?,?,10,?,?,?)",
            ((f"{days[i % 60].replace('-', '')}-{i:06}", 1 if i % 5 == 0 else i % 9999 + 2,
              "测试商品", "pending" if i % 4 == 0 else "completed",
              f"{days[i % 60]}T12:{i % 59:02}:00+08:00", "x" * 128) for i in range(50000)),
        )
        c.executemany(
            "INSERT INTO recharges(id,user_id,status,amount,points,paid_at) VALUES (?,1,'completed',1.25,125,?)",
            ((f"R{i}", days[i % 60]) for i in range(20000)),
        )
    db.update_settings(product_categories=["小类", "常规"], grab_enabled=False)


def measure(conn, render):
    for _ in range(3):
        render()
    trace = []
    conn.set_trace_callback(trace.append)
    try:
        render()
    finally:
        conn.set_trace_callback(None)
    timings = []
    for _ in range(21):
        start = time.perf_counter_ns()
        render()
        timings.append((time.perf_counter_ns() - start) / 1e6)
    return {"sql": len(trace), "median_ms": round(statistics.median(timings), 4)}


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="gshop_bench_") as tmp:
        os.environ.update(SHOP_DB_PATH=str(Path(tmp) / "test.db"), BOT_TOKEN="1:test", ADMIN_ID="1",
                          PYTHON_DOTENV_DISABLED="1")
        from gshop import pages_admin, pages_stock, pages_user
        from gshop.runtime import db, service

        try:
            seed(db)
            renders = {
                "settings": db.get_settings,
                "catalog_15": lambda: pages_user.page_list(1, "product", "小类"),
                "orders": lambda: pages_user.page_orders(1, "pending"),
                "admin": lambda: pages_admin.page_admin(1),
                "finance": pages_admin.page_admin_finance,
                "pool": pages_stock.page_admin_pool,
                "recharge": lambda: pages_user.page_recharge_confirm(10),
                "broadcast_users": lambda: sum(len(batch) for batch in db.iter_users(batch=500)),
            }
            stats = service.get_finance_stats()
            assert stats["total_orders"] == 50000 and stats["total_recharge"] == 25000
            assert stats["available"] == 22500 and stats["sold"] == 7500
            assert renders["broadcast_users"]() == 10000
            assert all(sum(b.callback_data.startswith(prefix) for row in render()[1].inline_keyboard
                           for b in row) == 15 for render, prefix in (
                               (renders["catalog_15"], "d:"), (renders["orders"], "od:")))
            conn = db._get_conn()
            print(json.dumps({k: measure(conn, f) for k, f in renders.items()}, indent=2))
        finally:
            db.close_all()


if __name__ == "__main__":
    main()
