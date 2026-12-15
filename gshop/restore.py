"""离线校验 GShopBot 快照，并将副本恢复到未使用的数据库路径。"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .backup import _copy_verified
from .db.mixins.core import SCHEMA_VERSION

# 这些核心列也存在于带迁移前备份的旧版本中。
_REQUIRED_COLUMNS = {
    "users": {"user_id", "points", "created_at"},
    "products": {"id", "kind", "points", "status", "created_at"},
    "orders": {"id", "user_id", "product_id", "points", "status", "created_at"},
    "recharges": {"id", "user_id", "amount", "points", "status", "created_at"},
    "settings": {"key", "value"},
}
_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _schema_version(conn: sqlite3.Connection) -> int:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table, required in _REQUIRED_COLUMNS.items():
        if table not in tables:
            raise ValueError(f"缺少 GShopBot 数据表 {table}")
        columns = {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}
        missing = required - columns
        if missing:
            raise ValueError(f"数据表 {table} 缺少字段 {', '.join(sorted(missing))}")
    if "schema_version" not in tables:
        return 0
    version = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]
    if not isinstance(version, int) or version < 0:
        raise ValueError("数据库结构版本记录无效")
    if version > SCHEMA_VERSION:
        raise ValueError(f"数据库结构版本 v{version} 超过当前程序支持的 v{SCHEMA_VERSION}")
    return version


def verify(source: Path) -> int:
    """以只读方式验证快照，返回数据库结构版本。"""
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        result = conn.execute("PRAGMA integrity_check(1)").fetchone()
        if result != ("ok",):
            raise ValueError(f"SQLite 完整性检查失败：{result[0] if result else '无结果'}")
        return _schema_version(conn)


def _require_unused_destination(destination: Path) -> None:
    for path in (destination, *(Path(f"{destination}{suffix}") for suffix in _SIDECAR_SUFFIXES)):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"恢复路径或关联文件已存在：{path}")


def restore(source: Path, destination: Path) -> int:
    """复制并验证 SQLite 快照，成功后一次性发布到全新路径。"""
    _require_unused_destination(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".restore-") as stage:
        copy = Path(stage) / "shop.db"
        _copy_verified(source, copy)
        with closing(sqlite3.connect(copy)) as conn:
            version = _schema_version(conn)
        copy.chmod(0o600)
        _require_unused_destination(destination)
        # 临时文件与目标在同一个文件系统，创建链接可原子发布并拒绝覆盖。
        os.link(copy, destination)
    return version


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify", help="验证快照的完整性和数据库结构版本")
    check.add_argument("source", type=Path, help="SQLite 快照路径")
    recover = commands.add_parser("restore", help="将已验证的快照恢复到全新路径")
    recover.add_argument("source", type=Path, help="SQLite 快照路径")
    recover.add_argument("destination", type=Path, help="未使用的数据库路径")
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            version = verify(args.source)
            print(f"快照校验通过，数据库结构版本 v{version}")
        else:
            version = restore(args.source, args.destination)
            print(f"已恢复至 {args.destination}，数据库结构版本 v{version}")
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        print(f"操作失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
