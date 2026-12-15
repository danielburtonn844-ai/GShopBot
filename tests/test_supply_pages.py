"""离线验证供需大厅、我的历史和审核队列的分页。"""

import asyncio
from unittest.mock import AsyncMock

import pytest


def _seed(db, uid, count, status="active", created_at="2026-04-10", category="A"):
    with db.atomic() as conn:
        conn.executemany(
            "INSERT INTO supply_posts(id,user_id,content,status,created_at,category) VALUES(?,?,?,?,?,?)",
            ((f"{uid}-{n:03}", uid, f"内容 {uid}-{n:03}", status, created_at, category) for n in range(count)),
        )


def _callbacks(keyboard):
    result = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert all(0 < len(value.encode()) <= 64 for value in result)
    return result


def test_my_posts_include_history_beyond_latest_200(db):
    from gshop.pages_supply import page_supply_mine

    _seed(db, 42, 20, status="rejected", created_at="2025-01-01")
    _seed(db, 43, 240)
    first, kb1 = page_supply_mine(42)
    second, kb2 = page_supply_mine(42, 1)
    assert "43-" not in first + second and "未通过" in first
    assert "42-019" in first and "42-010" in first and "42-009" not in first
    assert "42-009" in second and "42-000" in second and "42-010" not in second
    assert "sup:mine:1" in _callbacks(kb1)
    assert "sup:mine:0" in _callbacks(kb2) and "sup:mine:2" not in _callbacks(kb2)
    assert page_supply_mine(42, 2)[0] == first
    assert "还没有发布" in page_supply_mine(99)[0]


def test_review_queue_starts_with_oldest_and_visits_every_post(db):
    from gshop.pages_supply import page_admin_supply_review

    _seed(db, 43, 1, "pending_review", created_at="2024-01-01")
    _seed(db, 42, 56, "pending_review")
    _seed(db, 44, 5, "active", created_at="2023-01-01")
    details = []
    for page in range(6):
        text, keyboard = page_admin_supply_review(page)
        assert "待审 57 条" in text and f"第 {page + 1}/6 页" in text
        values = _callbacks(keyboard)
        details.extend(cb for cb in values if cb.startswith("a:sup:pd:"))
        if page < 5:
            assert f"a:sup:rv:{page + 1}" in values
        if page:
            assert f"a:sup:rv:{page - 1}" in values
    assert details == ["a:sup:pd:43-000"] + [f"a:sup:pd:42-{n:03}" for n in range(56)]
    assert "a:sup:rv:6" not in values
    assert page_admin_supply_review(99)[0] == page_admin_supply_review(5)[0]


def test_hall_counts_publishers_once_and_keeps_category(db):
    from gshop.pages_supply import page_supply_hall

    db.update_settings(supply_categories=["A", "B"])
    _seed(db, 41, 3)
    _seed(db, 42, 3)
    _seed(db, 43, 1, category="B")
    trace = []
    with db._get_conn() as conn:
        conn.set_trace_callback(trace.append)
        try:
            text, kb1 = page_supply_hall(100, category="A")
        finally:
            conn.set_trace_callback(None)
    queries = [q for q in trace if "FROM supply_posts" in q]
    assert len(queries) == 2 and "GROUP BY user_id" in queries[1]
    assert text.count("第 3 条") == 5 and "43-" not in text
    assert "sup:hall:1:0" in _callbacks(kb1)
    second, kb2 = page_supply_hall(100, 1, "A")
    assert "41-000" in second and "sup:hall:0:0" in _callbacks(kb2)
    assert "sup:hall:2:0" not in _callbacks(kb2)
    assert db.supply_post_counts_by_user([]) == {}


@pytest.mark.parametrize(("data", "expected"), [
    ("sup:mine", "42-010"),
    ("sup:mine:1", "42-000"),
    ("a:sup:rv", "42-000"),
    ("a:sup:rv:1", "42-010"),
])
def test_old_and_new_supply_buttons(db, monkeypatch, data, expected):
    from gshop import cb_supply

    _seed(db, 42, 11, status="pending_review")
    send = AsyncMock()
    monkeypatch.setattr(cb_supply, "send_or_edit", send)
    assert asyncio.run(cb_supply._dispatch_supply(None, None, 42, data, None))
    assert expected in send.await_args.args[1]
