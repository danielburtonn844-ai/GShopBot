"""支付平台和冷钱包轮询使用临时库及模拟网关。"""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from gshop import shop_service
from gshop.chain_watch import ChainTx
from gshop.kkpay import KKPay
from gshop.models import LOCAL_TZ, Recharge, User, now_iso


def _gateway(service, *responses):
    client = SimpleNamespace(check_payment=AsyncMock(side_effect=responses))
    service._get_gateway = Mock(return_value=client)
    return client


def _old_order(db, recharge_id="R-old"):
    db.save_user(User(user_id=42))
    db.save_recharge(Recharge(
        id=recharge_id, user_id=42, amount=5, points=50,
        created_at=(datetime.now(LOCAL_TZ) - timedelta(hours=3)).isoformat(),
    ))


@pytest.mark.parametrize("first_response", [TimeoutError("支付平台超时"), {}, {"status": None}])
def test_unknown_status_keeps_overdue_order_until_a_successful_retry(db, first_response):
    _old_order(db)
    service = shop_service.ShopService(db)
    client = _gateway(service, first_response, {"status": 1})

    assert asyncio.run(service.check_all_pending_recharges()) == []
    assert db.get_recharge("R-old").status == "pending"
    assert db.get_user(42).points == 0
    assert [r.id for r in asyncio.run(service.check_all_pending_recharges())] == ["R-old"]
    assert db.get_recharge("R-old").status == "completed"
    assert db.get_user(42).points == 50
    assert asyncio.run(service.check_all_pending_recharges()) == []
    assert client.check_payment.await_count == 2


def test_confirmed_unpaid_order_expires(db):
    _old_order(db)
    service = shop_service.ShopService(db)
    _gateway(service, {"status": 0})

    assert asyncio.run(service.check_all_pending_recharges()) == []
    assert db.get_recharge("R-old").status == "failed"
    assert db.get_user(42).points == 0


def test_request_timeout_leaves_overdue_order_pending(db, monkeypatch):
    _old_order(db)
    monkeypatch.setattr(shop_service, "GATEWAY_POLL_TIMEOUT", 0.01)
    service = shop_service.ShopService(db)
    client = _gateway(service)

    async def wait_for_response(_recharge_id):
        await asyncio.Event().wait()

    client.check_payment.side_effect = wait_for_response
    assert asyncio.run(service.check_all_pending_recharges()) == []
    client.check_payment.assert_awaited_once_with("R-old")
    assert db.get_recharge("R-old").status == "pending"


def test_kkpay_preserves_unknown_payment_status(monkeypatch):
    client = KKPay("mock", "mock")
    monkeypatch.setattr(client, "_post", AsyncMock(side_effect=[{}, {"statusText": "Pending"}]))

    assert asyncio.run(client.check_payment("R-old"))["status"] is None
    assert asyncio.run(client.check_payment("R-old"))["status"] == 0


def test_polling_preserves_manual_completion_during_gateway_request(db):
    _old_order(db)
    service = shop_service.ShopService(db)
    client = _gateway(service)

    async def report_unpaid(recharge_id):
        assert service.complete_recharge(recharge_id)
        return {"status": 0}

    client.check_payment.side_effect = report_unpaid
    assert asyncio.run(service.check_all_pending_recharges()) == []
    recharge = db.get_recharge("R-old")
    assert recharge.status == "completed" and recharge.paid_at
    assert db.get_user(42).points == 50


def test_platform_poll_continues_after_round_budget(db, monkeypatch):
    monkeypatch.setattr(shop_service, "GATEWAY_POLL_BATCH_SIZE", 3)
    for i in range(6):
        db.save_recharge(Recharge(id=f"R{i}", user_id=42, created_at=now_iso()))
    # Expire the first round after two requests, then leave time for all requests.
    initial = Mock(side_effect=[0, 0, 0, 51])
    monkeypatch.setattr(shop_service, "time", SimpleNamespace(monotonic=initial))
    service = shop_service.ShopService(db)
    client = _gateway(service, *([{"status": 0}] * 12))

    asyncio.run(service.check_all_pending_recharges())
    assert [call.args[0] for call in client.check_payment.await_args_list] == ["R0", "R1"]
    monkeypatch.setattr(shop_service, "time", SimpleNamespace(monotonic=lambda: 0))
    asyncio.run(service.check_all_pending_recharges())
    asyncio.run(service.check_all_pending_recharges())
    asyncio.run(service.check_all_pending_recharges())
    assert [call.args[0] for call in client.check_payment.await_args_list] == [
        "R0", "R1", "R2", "R3", "R4", "R5", "R0", "R1", "R2",
    ]


@pytest.mark.parametrize(("backlog_chain", "target_chain"), [("", "ton"), ("trc20", ""), ("ton", "ton")])
def test_chain_and_platform_search_their_pending_orders(db, monkeypatch, backlog_chain, target_chain):
    db.save_user(User(user_id=42))
    created = datetime.now(LOCAL_TZ)
    with db.atomic() as conn:
        conn.executemany(
            "INSERT INTO recharges(id, chain, created_at) VALUES (?, ?, ?)",
            [(f"R{i:03d}", backlog_chain, created.isoformat()) for i in range(205)],
        )
    order = Recharge(
        id="R-target", user_id=42, chain=target_chain, memo="R-target", amount=5, points=50,
        created_at=(created - timedelta(minutes=10)).isoformat(),
    )
    db.save_recharge(order)
    service = shop_service.ShopService(db)

    if target_chain:
        db.update_settings(
            pay_ton_enabled=True, ton_wallet_address="mock-ton",
            pay_tron_enabled=True, tron_wallet_address="mock-tron",
        )
        fetch_tron = AsyncMock()
        fetch_ton = AsyncMock(return_value=[ChainTx(
            txid="mock-tx", amount=Decimal(5), sender="mock-sender",
            timestamp=int(created.timestamp()), memo=order.memo,
        )])
        monkeypatch.setattr(shop_service, "fetch_tron_usdt_incoming", fetch_tron)
        monkeypatch.setattr(shop_service, "fetch_ton_usdt_incoming", fetch_ton)
        paid = asyncio.run(service.check_chain_recharges())
        fetch_tron.assert_not_awaited()
        fetch_ton.assert_awaited_once()
    else:
        client = _gateway(service, {"status": 1})
        paid = asyncio.run(service.check_all_pending_recharges())
        client.check_payment.assert_awaited_once_with(order.id)

    assert [r.id for r in paid] == [order.id]
    assert db.get_recharge(order.id).status == "completed"
    assert db.get_user(42).points == 50
