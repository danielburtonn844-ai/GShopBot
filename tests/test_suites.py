"""在独立进程中运行旧版自检脚本。原生 pytest 用例由 pytest 直接收集。"""

import os
import subprocess
import sys
import tempfile

import pytest
from legacy_suites import SUITES

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)


@pytest.mark.parametrize("script", SUITES)
def test_suite(script):
    path = os.path.join(BASE, script)
    # 每套脚本的临时库、WAL 和日志随子进程一起清理，连续跑多轮也不会堆积。
    with tempfile.TemporaryDirectory(prefix="gshop_suite_") as tmp:
        env = dict(
            os.environ,
            TMPDIR=tmp,
            SHOP_DB_PATH=os.path.join(tmp, "shop.db"),
            DATA_DIR=tmp,
            LOG_DIR=tmp,
            HEALTH_FILE=os.path.join(tmp, "health"),
            PYTHON_DOTENV_DISABLED="1",
            BOT_TOKEN="test:token",
            ADMIN_ID="100000000",
            OKPAY_ID="",
            OKPAY_TOKEN="",
            KKPAY_ID="",
            KKPAY_TOKEN="",
        )
        proc = subprocess.run(
            [sys.executable, path],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=1800,
        )
    tail = "\n".join((proc.stdout or "").splitlines()[-20:])
    err = "\n".join((proc.stderr or "").splitlines()[-10:])
    assert proc.returncode == 0, f"{script} 退出码 {proc.returncode}\n--- stdout 尾部 ---\n{tail}\n--- stderr 尾部 ---\n{err}"
    assert "Task was destroyed but it is pending!" not in proc.stderr, f"{script} 退出时还有未完成的后台任务\n{err}"
