"""验证报表口径、设置事务和旧记录的分页边界。"""

from datetime import date


def test_reports_use_the_same_day_bounds(db):
    with db.atomic() as conn:
        conn.executemany(
            "INSERT INTO users(user_id, points, created_at) VALUES (?, ?, ?)",
            [(1, 3, '2026-12-30T23:59:59+08:00'), (2, 0, '2026-12-31T00:00:00+08:00'),
             (3, 0, '2026-12-31T23:59:59+08:00'), (4, 5, '2027-01-01T00:00:00+08:00')],
        )
        conn.executemany(
            "INSERT INTO orders(id, status, points) VALUES (?, ?, ?)",
            [('20261231-A', 'pending', 10), ('20261231-B', 'completed', 20),
             ('20261231-C', 'refunded', 30), ('20261231D', 'cancelled', 40),
             ('20270101-E', 'processing', 50)],
        )
        conn.executemany(
            "INSERT INTO recharges(id, status, amount, points, paid_at) VALUES (?, ?, ?, ?, ?)",
            [('R1', 'completed', 1.25, 12, '2026-12-31T00:00:00+08:00'),
             ('R2', 'completed', 2.5, 25, '2026-12-31T23:59:59+08:00'),
             ('R3', 'completed', 7.0, 70, '2027-01-01T00:00:00+08:00'),
             ('R4', 'pending', 9.0, 90, '2026-12-31T12:00:00+08:00')],
        )
        conn.execute("INSERT INTO supply_posts(id, status) VALUES ('S1', 'pending_review')")
        conn.execute("INSERT INTO products(id, kind, delivery_mode) VALUES ('P1', 'report', 'pool')")
        conn.executemany("INSERT INTO stock_items(product_id, status) VALUES ('P1', ?)",
                         [('available',), ('sold',), ('delivered',)])

    day = date(2026, 12, 31)
    overview = db.shop_stats(day, include_totals=False)
    assert overview == dict(available=1, sold=2, pending_orders=1, processing_orders=1,
                            today_orders=3, today_recharge=3.75, total_users=4, today_users=2, review=1)
    finance = db.shop_stats(day, include_totals=True)
    assert finance == dict(
        {key: overview[key] for key in overview.keys() - {'processing_orders', 'review'}},
        pool_products=1, total_orders=5, completed_orders=1, total_spent=80, active_users=2,
        total_products=1, product_count=0, report_count=1, total_recharge=10.75, total_points=107,
    )


def test_settings_savepoint_rolls_back_failed_group(db):
    import sqlite3

    import pytest

    db.update_settings(points_rate=0, pay_okpay_enabled=False, internal_probe="cursor")
    settings = db.get_settings()
    assert settings['points_rate'] == 0 and settings['pay_okpay_enabled'] is False
    assert 'internal_probe' not in settings
    settings['product_categories'].append('临时分类')
    assert db.get_settings()['product_categories'] == []

    with db._get_conn() as conn:
        conn.execute("CREATE TEMP TRIGGER refuse_setting BEFORE INSERT ON settings "
                     "WHEN NEW.key = 'welcome_text' BEGIN SELECT RAISE(ABORT, '模拟写入失败'); END")
        with pytest.raises(sqlite3.IntegrityError):
            db.update_settings(points_rate=30, welcome_text='新欢迎语')
        assert db.get_setting('points_rate') == 0
        assert db.get_setting('welcome_text') is None


def test_pool_and_recharge_history_show_older_records(db):
    from gshop.pages_stock import page_admin_pool
    from gshop.pages_user import page_recharge_history

    with db.atomic() as conn:
        conn.executemany("INSERT INTO products(id, name, is_top) VALUES (?, '置顶', 1)",
                         [(f'F{i}',) for i in range(201)])
        conn.executemany("INSERT INTO products(id, name, delivery_mode) VALUES (?, ?, 'pool')",
                         [(f'P{i:02}', f'库存{i}') for i in range(16)])
        conn.execute("INSERT INTO stock_items(product_id, status) VALUES ('P00', 'delivered')")
        conn.executemany("INSERT INTO recharges(id, user_id) VALUES (?, 42)",
                         [(f'R{i:02}',) for i in range(16)])

    pool_text, _ = page_admin_pool(1)
    assert '第 2/2 页' in pool_text and '库存0：现货 <code>0</code> · 已售 <code>1</code>' in pool_text
    recharge_text, _ = page_recharge_history(42, 1)
    assert '<code>R00</code>' in recharge_text and '<code>R01</code>' not in recharge_text


def test_grabber_rankings_include_members_after_the_old_limit(db):
    with db.atomic() as conn:
        conn.executemany("INSERT INTO grabbers(user_id, seq) VALUES (?, ?)", [(i, i) for i in range(1, 204)])
        conn.execute("UPDATE grabbers SET completed_orders = 12, total_commission = 5 WHERE seq IN (201, 202)")
        conn.execute("UPDATE grabbers SET completed_orders = 999, total_commission = 999, status = 'blacklist' WHERE seq = 203")
    by_done, by_commission = db.grabber_rankings()
    assert [g.seq for g in by_done[:2]] == [201, 202]
    assert [g.seq for g in by_commission[:2]] == [201, 202]


def test_iter_users_paginates_null_empty_and_tied_times(db):
    with db.atomic() as conn:
        conn.executemany("INSERT INTO users(user_id, created_at) VALUES (?, ?)",
                         [(1, ''), (2, None), (3, None), (4, ''), (5, '2026-12-31'),
                          (6, '2026-12-31'), (7, '2026-12-31')])
    assert [[u.user_id for u in chunk] for chunk in db.iter_users(batch=2)] == [[2, 3], [1, 4], [5, 6], [7]]
