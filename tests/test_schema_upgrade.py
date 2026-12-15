"""在早期管理员表样本上验证升级与中断回滚。"""

import sqlite3
from contextlib import closing

import pytest

from gshop.db.mixins.core import SCHEMA_VERSION, CoreMixin
from gshop.models import Database


def _legacy_database(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript('''
            CREATE TABLE admins(user_id INTEGER PRIMARY KEY, name TEXT, permissions TEXT);
            INSERT INTO admins VALUES (42, '原管理员', '["manage_orders"]');
        ''')


def test_older_admins_survive_migration_and_are_backed_up(tmp_path):
    path = tmp_path / 'shop.db'
    _legacy_database(path)
    db = Database(path)
    try:
        with db._get_conn() as conn:
            user = conn.execute('SELECT * FROM admins').fetchone()
            assert (user['user_id'], user['name'], user['permissions'], user['added_by']) == (
                42, '原管理员', '["manage_orders"]', 0,
            )
            version_info = tuple(conn.execute('SELECT * FROM schema_version').fetchone())
            assert version_info[0] == SCHEMA_VERSION
        Database(path)
        with db._get_conn() as conn:
            assert tuple(conn.execute('SELECT * FROM schema_version').fetchone()) == version_info
    finally:
        db.close_all()

    snapshot, = (tmp_path / 'backups').iterdir()
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert conn.execute('SELECT * FROM admins').fetchall() == [(42, '原管理员', '["manage_orders"]')]
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'schema_version'").fetchone()


def test_failed_migration_leaves_legacy_schema_intact(tmp_path, monkeypatch):
    path = tmp_path / 'shop.db'
    _legacy_database(path)
    create_indexes = CoreMixin._schema_indexes

    def fail_after_indexes(db, conn):
        create_indexes(db, conn)
        raise sqlite3.OperationalError('模拟升级失败')

    with monkeypatch.context() as patch:
        patch.setattr(CoreMixin, '_schema_indexes', fail_after_indexes)
        with pytest.raises(sqlite3.OperationalError, match='模拟升级失败'):
            Database(path)

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')").fetchall() == [('admins',)]
        assert conn.execute('SELECT * FROM admins').fetchall() == [(42, '原管理员', '["manage_orders"]')]
    assert len(list((tmp_path / 'backups').iterdir())) == 1

    db = Database(path)
    try:
        assert db.get_admin(42).name == '原管理员'
    finally:
        db.close_all()
