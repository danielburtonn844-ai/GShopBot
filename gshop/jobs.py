"""后台任务（v2.5.0）：充值轮询、链上监听、经营日报、自动备份。

六个常驻协程由 post_init 统一拉起：
- auto_check_recharges：每 60 秒轮询支付平台待支付充值单，到账自动加分并通知
- auto_check_chain_recharges：每 45 秒轮询冷钱包链上入账（v2.5.0），匹配单号/尾数自动入账
- auto_grab_housekeeping：每 60 秒检查抢单超时、预警和解冻
- daily_report：默认每天 08:05（东八区）给全体管理员推送今日与累计数据
- auto_backup：每天 04:30（东八区）生成快照，启动时补上最近一次错过的备份
- auto_heartbeat：每 30 秒写一次事件循环心跳

所有任务循环都带异常兜底：单次失败只记日志，绝不让协程退出。
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

from . import backup as snapshots
from .healthcheck import HEARTBEAT_INTERVAL
from .models import LOCAL_TZ, now_iso
from .runtime import BASE_DIR, VERSION, db, grab, service
from .singleton import write_health

logger = logging.getLogger(__name__)

# 备份目录与保留份数
BACKUP_DIR = os.environ.get("BACKUP_DIR") or os.path.join(BASE_DIR, "backups")


def _backup_retention() -> int:
    raw = os.environ.get("BACKUP_KEEP") or "7"
    try:
        count = int(raw)
        if count > 0:
            return count
    except ValueError:
        pass
    logger.warning("BACKUP_KEEP 必须是正整数，使用默认保留份数 7")
    return 7


BACKUP_KEEP = _backup_retention()


async def _wait_for_stop(stop: asyncio.Event | None, delay: float) -> bool:
    """等待下一轮。停机信号只打断间隔等待，让正在处理的一轮正常收尾。"""
    if stop is None:
        await asyncio.sleep(delay)
        return False
    try:
        await asyncio.wait_for(stop.wait(), timeout=delay)
        return True
    except asyncio.TimeoutError:
        return stop.is_set()


# ==================================================================
# 充值轮询
# ==================================================================

async def auto_check_recharges(stop: asyncio.Event | None = None) -> None:
    """每 60 秒轮询一次待支付充值单，到账后自动加积分并通知。"""
    while not await _wait_for_stop(stop, 60):
        try:
            paid_list = await service.check_all_pending_recharges()
            for r in paid_list:
                await service.notify_user_recharge_success(r)
                await service.notify_admins_recharge_paid(r)
        except Exception as exc:
            logger.warning("自动轮询充值失败：%s", exc)


async def auto_check_chain_recharges(stop: asyncio.Event | None = None) -> None:
    """每 45 秒轮询一次冷钱包链上入账（v2.5.0），匹配到待支付单自动加积分并通知。

    只在对应渠道开启且配置了收款地址时才会真正请求链上 API（见 check_chain_recharges），
    未开启时每轮空转一次内存判断，开销可忽略。
    """
    while not await _wait_for_stop(stop, 45):
        try:
            paid_list = await service.check_chain_recharges()
            for r in paid_list:
                await service.notify_user_recharge_success(r)
                await service.notify_admins_recharge_paid(r)
        except Exception as exc:
            logger.warning("链上充值轮询失败：%s", exc)


# ==================================================================
# 抢单后台三件套（v2.6.0）：超时释放重派 / 超时前预警 / 佣金到期解冻
# ==================================================================

async def auto_grab_housekeeping(stop: asyncio.Event | None = None) -> None:
    """每 60 秒扫一轮抢单模块的时效事务。

    三个子任务各自独立兜底，互不影响；抢单模块未开启（grab.enabled=False）时
    只做内存判断，开销可忽略。
    """
    while not await _wait_for_stop(stop, 60):
        try:
            await grab.check_warns()
        except Exception as exc:
            logger.warning("抢单超时预警扫描失败：%s", exc)
        try:
            await grab.check_timeouts()
        except Exception as exc:
            logger.warning("抢单超时释放扫描失败：%s", exc)
        try:
            await grab.release_due_commissions()
        except Exception as exc:
            logger.warning("佣金到期解冻扫描失败：%s", exc)


# ==================================================================
# 经营日报
# ==================================================================

def _seconds_until(hour: int, minute: int) -> float:
    """距本地时区下一个 hour:minute 的秒数（今天已过点则算明天）。"""
    now = datetime.now(LOCAL_TZ)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def build_daily_report() -> str:
    """组装经营日报文本（今日 + 累计 + 库存池 + 供需）。"""
    from .runtime import supply  # 延迟导入，保持 jobs 可独立单测

    s = service.get_finance_stats()
    try:
        sup = supply.stats()
    except Exception:
        sup = {}
    lines = [
        f"📊 <b>经营日报</b>（{datetime.now(LOCAL_TZ).strftime('%Y-%m-%d')}）",
        "",
        f"📦 今日订单：<code>{s['today_orders']}</code> 笔（待处理 {s['pending_orders']}）",
        f"💰 今日充值：<code>{s['today_recharge']:.2f}</code> USDT",
        f"👥 今日新增用户：<code>{s['today_users']}</code> 人",
        "",
        f"🗄 累计：用户 {s['total_users']} · 订单 {s['total_orders']} · 充值 {s['total_recharge']:.2f} USDT",
        f"🛍 在售商品：{s['total_products']} 个（商品 {s['product_count']} / 报单 {s['report_count']}）",
        f"📦 库存池：现货 {s.get('available', 0)} 件 · 已售 {s.get('sold', 0)} 件",
    ]
    if sup:
        lines.append(
            f"📢 供需：今日 +{sup.get('today_cnt', 0)} 条 · 累计 {sup.get('total_cnt', 0)} 条"
            f" · 累计收入 {sup.get('total_income', 0)} 积分"
        )
    lines += ["", f"🤖 版本 v{VERSION} · 运行正常"]
    return "\n".join(lines)


def _daily_task_hour() -> int:
    """读取日报触发小时（0~23 点，东八区）。"""
    try:
        hour = int(db.get_setting("daily_task_hour", 8))
        return max(0, min(23, hour))
    except Exception:
        return 8


async def daily_report(stop: asyncio.Event | None = None) -> None:
    """按数据库配置给全体管理员推送经营日报。"""
    while not await _wait_for_stop(stop, _seconds_until(_daily_task_hour(), 5)):
        try:
            if not db.get_setting("daily_report_enabled", True):
                continue
            bot = service._bot
            if not bot:
                continue
            text = await asyncio.to_thread(build_daily_report)
            for admin in db.list_admins():
                try:
                    await bot.send_message(chat_id=admin.user_id, text=text, parse_mode="HTML")
                    await asyncio.sleep(0.05)
                except Exception as exc:
                    logger.warning("日报发送失败 admin=%s: %s", admin.user_id, exc)
        except Exception as exc:
            logger.warning("经营日报任务失败：%s", exc)


# ==================================================================
# 自动备份
# ==================================================================

def do_backup() -> str:
    """保留同步入口，直接调用者仍可取得已校验的本地备份路径。"""
    return str(snapshots.backup(Path(db.path), Path(BACKUP_DIR), BACKUP_KEEP))


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _backup_if_due() -> str | None:
    now = datetime.now(LOCAL_TZ)
    slot = now.replace(hour=4, minute=30, second=0, microsecond=0)
    if slot > now:
        slot -= timedelta(days=1)
    if snapshots.has_recent_backup(Path(BACKUP_DIR), slot.timestamp(), now.timestamp()):
        return None
    return do_backup()


async def auto_backup(stop: asyncio.Event | None = None) -> None:
    """启动时检查是否需要补做备份，失败时等候一段时间再重试。"""
    delay = 0.0
    while not await _wait_for_stop(stop, delay):
        delay = _seconds_until(4, 30)
        try:
            if not db.get_setting("daily_backup_enabled", True):
                continue
            dest = await asyncio.to_thread(_backup_if_due)
            if dest:
                logger.info("自动备份完成：%s", dest)
        except Exception as exc:
            logger.warning("自动备份失败：%s", exc)
            delay = min(delay, 300.0)


async def auto_heartbeat(health_file: str, stop: asyncio.Event | None = None) -> None:
    """事件循环启动后更新心跳。停止和取消时清空标记。"""
    try:
        while True:
            write_health(health_file, now_iso())
            if await _wait_for_stop(stop, HEARTBEAT_INTERVAL):
                return
    finally:
        write_health(health_file, "")
