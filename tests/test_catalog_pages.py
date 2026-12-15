"""商品、报单、搜索与分类管理的离线分页回归。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gshop.models import Admin, Product


def _callbacks(keyboard):
    data = [btn.callback_data for row in keyboard.inline_keyboard for btn in row]
    assert all(1 <= len(item.encode()) <= 64 for item in data)
    return data


def _click(monkeypatch, context, data):
    from gshop import cb_admin, cb_user

    module, dispatch = (
        (cb_admin, cb_admin._dispatch_admin) if data.startswith("a:") else (cb_user, cb_user._dispatch_user)
    )
    send = AsyncMock()
    monkeypatch.setattr(module, "send_or_edit", send)
    assert asyncio.run(dispatch(None, context, 1, data, None))
    _, text, keyboard = send.await_args.args
    return text, _callbacks(keyboard)


@pytest.mark.parametrize(("kind", "route"), [("product", "m:shop"), ("report", "m:report")])
def test_visible_catalog_pagination(db, monkeypatch, kind, route):
    db.set_setting("product_categories", [str(i) for i in range(12)])
    with db.atomic() as conn:
        for i in range(70):
            db.save_product(Product(f"X{i}", kind=kind, category="11", status="off", is_top=True), conn)
        for i in range(30):
            db.save_product(Product(
                f"P{i:02}", name=f"产品{i}", kind=kind, category="11",
                is_top=i == 0, status="sold_out" if i == 29 else "on",
            ), conn)
        db.save_product(Product("Other", name="其他分类", kind=kind, category="0", is_top=True), conn)
    ctx = SimpleNamespace(user_data={})
    _, all_items = _click(monkeypatch, ctx, route)
    assert f"{route}:11" in all_items and f"{route}::1" in all_items
    assert "d:Other" in all_items
    assert _click(monkeypatch, ctx, f"{route}:")[1] == all_items
    assert _click(monkeypatch, ctx, f"{route}:88:-1")[1] == all_items
    text, first = _click(monkeypatch, ctx, f"{route}:11")
    assert "🟡" in text and f"{route}:11:1" in first
    _, second = _click(monkeypatch, ctx, f"{route}:11:1")
    assert f"{route}:11:0" in second and f"{route}:11:2" not in second
    ids = [key for key in first + second if key.startswith("d:")]
    assert ids == ["d:P00"] + [f"d:P{i:02}" for i in range(29, 0, -1)]
    assert _click(monkeypatch, ctx, f"{route}:11:0")[1] == first


def test_catalog_stock_queries_and_message_limits(db):
    from gshop.pages_admin import page_admin_prod
    from gshop.pages_user import page_list, page_search_results

    category = '"' * 12
    with db.atomic() as conn:
        for i in range(15):
            pid = f"P{i}"
            db.save_product(Product(
                pid, name='"' * 64, category=category, points=10_000_000, stock=42,
                description="匹配", tags=["hot", "new", "limited", "recommend"], delivery_mode="pool",
            ), conn)
            if i:
                db.add_stock_item(pid, "text", conn=conn)
        db.add_stock_item("P1", "text", conn=conn)
        db.take_stock_item("P1", "OD", 1, conn)
        db.add_stock_item("P2", "text", conn=conn)
        item = db.take_stock_item("P2", "OD2", 2, conn)
        db.mark_stock_item_delivered(item.id, "OD2", 2, conn)
    assert db.stock_counts(["P1", "P2"], "sold") == {"P1": 1, "P2": 1}
    assert db.stock_counts([]) == {}

    for render in (lambda: page_list(1, "product"), lambda: page_search_results(1, "product", "匹配"), page_admin_prod):
        statements = []
        with db._get_conn() as conn:
            conn.set_trace_callback(statements.append)
            try:
                text, buttons = render()
            finally:
                conn.set_trace_callback(None)
        assert sum("FROM stock_items" in sql for sql in statements) == 1
        assert text.count(" 1 件") == 14 and text.count(" 0 件") == 1
        assert "&quot;" in text and len(text) <= 4096
        _callbacks(buttons)


def test_search_paging_and_expiry(db, monkeypatch):
    from gshop.handlers_message import _handle_user_states

    keyword = "搜索词" * 10
    with db.atomic() as conn:
        for i in range(16):
            db.save_product(Product(f"P{i:02}", name=f"产品{i}", description=keyword), conn)
        db.save_product(Product("sold", name=keyword, status="sold_out"), conn)
        db.save_product(Product("report", name=keyword, kind="report"), conn)
    ctx = SimpleNamespace(user_data={})
    _click(monkeypatch, ctx, "m:search:product")
    message = SimpleNamespace(reply_text=AsyncMock())
    state = ctx.user_data["state"]
    assert asyncio.run(_handle_user_states(None, ctx, 1, message, keyword, "", state))
    assert "state" not in ctx.user_data
    first = _callbacks(message.reply_text.await_args.kwargs["reply_markup"])
    more = next(key for key in first if key.startswith("m:found:"))
    text, last = _click(monkeypatch, ctx, more)
    assert keyword in text and [key for key in last if key.startswith("d:")] == ["d:P00"]
    previous = next(key for key in last if key.startswith("m:found:"))
    assert _click(monkeypatch, ctx, previous)[1] == first
    ctx.user_data.clear()
    text, expired = _click(monkeypatch, ctx, more)
    assert "过期" in text and "m:search:product" in expired


def test_admin_product_pages_and_complete_counts(db, monkeypatch):
    from gshop.pages_admin import page_admin_pcats

    db.save_admin(Admin(user_id=1))
    db.set_setting("product_categories", ["全部分类", "未使用"])
    with db.atomic() as conn:
        for i in range(501):
            db.save_product(Product(f"P{i:03}", name=f"产品{i}", status="off", category="全部分类"), conn)
    _, first = _click(monkeypatch, None, "a:prod")
    assert "a:pedit:P500" in first and "a:prod:1" in first
    _, second = _click(monkeypatch, None, "a:prod:1")
    assert "a:pedit:P485" in second and "a:prod:0" in second
    assert "使用中 501" in page_admin_pcats()[0]
