"""新测试按用例隔离运行时数据，既有脚本仍由 test_suites 在子进程中运行。"""

import pytest
from legacy_suites import SUITES

collect_ignore = SUITES


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    for key, value in {
        "SHOP_DB_PATH": str(path),
        "DATA_DIR": str(tmp_path),
        "LOG_DIR": str(tmp_path / "logs"),
        "HEALTH_FILE": str(tmp_path / "health"),
        "PYTHON_DOTENV_DISABLED": "1",
        "BOT_TOKEN": "1:test",
        "ADMIN_ID": "",
        "OKPAY_ID": "",
        "OKPAY_TOKEN": "",
        "KKPAY_ID": "",
        "KKPAY_TOKEN": "",
    }.items():
        monkeypatch.setenv(key, value)

    from gshop import jobs, runtime

    # 各 handler 持有对同一个实例的引用，保持对象身份以便在用例间切换数据库。
    database = runtime.db
    if database.path != path:
        database.__init__(path)
    monkeypatch.setattr(jobs, "BACKUP_DIR", str(tmp_path / "backups"))
    try:
        yield database
    finally:
        database.close_all()
