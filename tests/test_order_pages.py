"""用临时库验证历史订单筛选、翻页和 Telegram 按钮路由。"""
import asyncio
from unittest.mock import AsyncMock

import pytest


def _seed(db, count, status="pending", uid=42):
    # 故意让所有订单的时间相同，验证同一秒内多单的排序。
    with db.atomic() as conn:
        conn.executemany(
            "INSERT INTO orders(id,user_id,product_name,username,status,created_at,reply_content) "
            "VALUES (?,?,'商品 <A>','buyer',?,'2026-05-10T12:00:00+08:00','详情正文')",
            ((f"{uid}-{n:03}", uid, status) for n in range(count)),
        )


def _callbacks(keyboard):
    values = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert all(0 < len(value.encode()) <= 64 for value in values)
    return values


def test_user_orders_filter_before_limit(db):
    from gshop.models import Order
    from gshop.pages_user import page_orders

    _seed(db, 120, "completed")
    _seed(db, 1, "refunded", uid=43)
    db.insert_order(Order("old", user_id=42, created_at="2025-01-01", status="refunded", stock_item_id=1))
    trace = []
    conn = db._get_conn()
    conn.set_trace_callback(trace.append)
    try:
        text, keyboard = page_orders(42, "refunded")
    finally:
        conn.set_trace_callback(None)
        conn.close()
    assert "📦" in text and "old" in text and "43-000" not in text
    assert "od:old" in _callbacks(keyboard)
    queries = [sql.lower() for sql in trace if "from orders" in sql.lower()]
    assert len(queries) == 1
    assert "limit 16" in queries[0] and "select *" not in queries[0] and "reply_content" not in queries[0]


def test_user_pages_keep_status_and_order(db):
    from gshop.pages_user import page_orders

    _seed(db, 30)
    first, kb1 = page_orders(42, "pending")
    second, kb2 = page_orders(42, "pending", 1)
    assert "@buyer" not in first and "商品 &lt;A&gt;" in second
    assert "m:ofl:pending:1" in _callbacks(kb1)
    assert "m:ofl:pending:0" in _callbacks(kb2)
    assert "m:ofl:pending:2" not in _callbacks(kb2)
    detail = [cb for kb in (kb1, kb2) for cb in _callbacks(kb) if cb.startswith("od:")]
    assert detail == [f"od:42-{n:03}" for n in reversed(range(30))]
    # 旧页码已无数据，回到对应状态的首页。
    assert page_orders(42, "pending", 2)[0] == first
    assert "暂无订单" in page_orders(42, "cancelled")[0]


def test_admin_counts_and_last_page(db):
    from gshop.pages_admin import page_admin_order

    _seed(db, 219, "cancelled")
    _seed(db, 2, "pending", uid=43)
    text, keyboard = page_admin_order("cancelled", 99)
    values = _callbacks(keyboard)
    assert "共 219 条" in text and "第 15/15 页" in text
    assert "@buyer" in text and "43-001" not in text
    assert "a:of:cancelled:13" in values and "a:of:cancelled:15" not in values
    assert len([cb for cb in values if cb.startswith("a:od:")]) == 9
    assert "共 221 条" in page_admin_order()[0]
    assert "共 0 条" in page_admin_order("refunded")[0]


def test_summary_does_not_alter_full_order_api(db):
    from gshop.pages_user import page_orders

    _seed(db, 15)
    with db.atomic() as conn:
        conn.execute("UPDATE orders SET product_name = ?", ("A" * 1000,))
    text, _ = page_orders(42)
    assert len(text) < 4096 and "…" in text and "详情正文" not in text
    orders = db.list_orders(user_id=42, status="pending", created_after="2026-05", created_before="2026-06")
    assert len(orders) == 15 and orders[0].reply_content == "详情正文"
    assert orders[0].product_name == "A" * 1000
    assert [o.id for o in db.list_order_summaries(user_id=42)] == [o.id for o in orders]


@pytest.mark.parametrize(("data", "detail"), [
    ("m:orders", "od:42-015"),
    ("m:ofl:pending", "od:42-015"),
    ("m:ofl:pending:1", "od:42-000"),
    ("a:order", "a:od:42-015"),
    ("a:of:pending", "a:od:42-015"),
    ("a:of:pending:1", "a:od:42-000"),
])
def test_callback_routes(db, monkeypatch, data, detail):
    from gshop import cb_admin, cb_user
    from gshop.models import Admin

    _seed(db, 16)
    if data.startswith("a:"):
        db.save_admin(Admin(42))
        handler = cb_admin._dispatch_admin
    else:
        handler = cb_user._dispatch_user
    send = AsyncMock()
    monkeypatch.setattr(cb_admin, "send_or_edit", send)
    monkeypatch.setattr(cb_user, "send_or_edit", send)
    assert asyncio.run(handler(None, None, 42, data, None))
    assert detail in _callbacks(send.await_args.args[2])


def test_user_admin_count_and_order_history(db):
    from gshop.models import User
    from gshop.pages_admin import page_admin_user_detail, page_admin_user_orders

    db.save_user(User(42, username="target"))
    _seed(db, 1003)
    _seed(db, 2, uid=43)
    text, _ = page_admin_user_detail(42)
    assert "订单数：<code>1003</code>" in text
    first, keyboard = page_admin_user_orders(42)
    assert "a:uo:42:1" in _callbacks(keyboard)
    assert "@target" in first and "43-001" not in first
    last, keyboard = page_admin_user_orders(42, 66)
    assert "42-000" in last and "第 67 页" in last
    assert "a:uo:42:65" in _callbacks(keyboard)
    assert "a:uo:42:67" not in _callbacks(keyboard)
    assert page_admin_user_orders(42, 67)[0] == first


def test_admin_same_time_users_and_points(db):
    from gshop.pages_admin import page_admin_user, page_admin_user_points

    with db.atomic() as conn:
        conn.executemany("INSERT INTO users(user_id, created_at) VALUES (?, '2026-01-01')", [(n,) for n in range(1, 32)])
        for i in range(11):
            db.add_point_record(1, 1, i + 1, f"积分记录-{i:02}", conn=conn)
        db.add_point_record(2, 100, 100, "其他用户", conn=conn)
    users = []
    for page in range(3):
        title, kb = page_admin_user(page)
        assert f"共 31 人） · 第 {page + 1}/3 页" in title
        users.extend(cb for cb in _callbacks(kb) if cb.startswith("a:ud:"))
    assert users == [f"a:ud:{uid}" for uid in range(31, 0, -1)]
    points, keyboard = page_admin_user_points(1)
    assert "积分记录-10" in points and "积分记录-00" not in points and "其他用户" not in points
    assert "a:uph:1:1" in _callbacks(keyboard)
    last, keyboard = page_admin_user_points(1, 1)
    assert "积分记录-00" in last and "积分记录-01" not in last
    assert "a:uph:1:0" in _callbacks(keyboard) and "a:uph:1:2" not in _callbacks(keyboard)


def test_user_admin_routes(db, monkeypatch):
    from gshop import cb_admin
    from gshop.models import Admin

    db.save_admin(Admin(42))
    with db.atomic() as conn:
        conn.executemany("INSERT INTO users(user_id) VALUES (?)", [(n,) for n in range(1, 17)])
        for i in range(11):
            db.add_point_record(1, 1, i + 1, f"积分记录-{i:02}", conn=conn)
    _seed(db, 16, uid=1)
    send = AsyncMock()
    monkeypatch.setattr(cb_admin, "send_or_edit", send)
    for route in ("a:user", "a:uo:1", "a:uph:1"):
        assert asyncio.run(cb_admin._dispatch_admin(None, None, 42, route, None))
        assert f"{route}:1" in _callbacks(send.await_args.args[2])
        assert asyncio.run(cb_admin._dispatch_admin(None, None, 42, f"{route}:1", None))
        assert f"{route}:0" in _callbacks(send.await_args.args[2])
