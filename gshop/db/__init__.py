"""数据层包：Database 由各领域 mixin 组合而成。

拆分前是单个 2639 行、102 个方法的 God Class；现在按领域分成
13 个 mixin，每个 100~500 行。对外接口完全不变：
`from gshop.models import Database` 与 `db.get_user(...)` 全部照旧可用。

| mixin | 领域 |
|---|---|
| CoreMixin | 连接、事务、建表与迁移 |
| UserMixin | 用户 |
| ProductMixin | 商品 |
| OrderMixin | 订单 |
| RechargeMixin | 充值单与链上防重 |
| AdminMixin | 管理员 |
| ChannelMixin | 频道 |
| SettingMixin | 设置项 |
| PointMixin | 积分流水与操作日志 |
| SupplyMixin | 付费供需 |
| StockMixin | 库存池与到货提醒 |
| GrabMixin | 抢单派单（接单员/佣金/提现/申诉） |
| ReportMixin | 跨表只读经营统计 |

业务读写按表分组，跨表统计统一在 ReportMixin 中处理，
跨表事务仍在 `core.atomic()` 里完成，不跨 mixin 建索引假设。

审计 P2-2：本模块原先用 `from .base import *` / `from .schema import *`
把两百多个名字无声明地泼进命名空间，IDE 补全与静态检查全部失效。
现在全部改成显式 re-export，`__all__` 就是对外契约的全部。
"""
from __future__ import annotations

from .base import (
    APPEAL_STATUS,
    COMMISSION_STATUS,
    GRAB_STATUS,
    GRABBER_STATUS,
    LOCAL_TZ,
    ORDER_STATUS,
    PRIORITY,
    PRODUCT_KINDS,
    PRODUCT_STATUS,
    TAGS,
    WITHDRAW_STATUS,
    escape_html,
    fmt_time,
    format_duration,
    format_usdt,
    gen_product_id,
    gen_recharge_id,
    gen_supply_id,
    gen_withdraw_id,
    now_iso,
    now_str,
    safe_float,
)
from .mixins.admin import AdminMixin
from .mixins.channel import ChannelMixin
from .mixins.core import CoreMixin
from .mixins.grab import GrabMixin
from .mixins.order import OrderMixin
from .mixins.point import PointMixin
from .mixins.product import ProductMixin
from .mixins.recharge import RechargeMixin
from .mixins.reports import ReportMixin
from .mixins.setting import SettingMixin
from .mixins.stock import StockMixin
from .mixins.supply import SupplyMixin
from .mixins.user import UserMixin
from .schema import (
    STOCK_STATUS,
    STOCK_TYPES,
    SUPPLY_CHANNELS,
    Admin,
    AuditLog,
    Channel,
    GrabAppeal,
    Grabber,
    GrabCommission,
    Order,
    PointRecord,
    Product,
    Recharge,
    StockItem,
    SupplyPost,
    User,
    Withdrawal,
)


class Database(
    CoreMixin, UserMixin, ProductMixin, OrderMixin, RechargeMixin, AdminMixin,
    ChannelMixin, SettingMixin, PointMixin, SupplyMixin, StockMixin, GrabMixin, ReportMixin,
):
    """SQLite 持久化门面：所有领域方法由 mixin 提供，自身不再定义业务方法。"""


__all__ = [
    "Database",
    "LOCAL_TZ", "ORDER_STATUS", "PRODUCT_STATUS", "PRODUCT_KINDS",
    "TAGS", "PRIORITY", "GRABBER_STATUS", "GRAB_STATUS",
    "COMMISSION_STATUS", "WITHDRAW_STATUS", "APPEAL_STATUS",
    "now_iso", "now_str", "fmt_time", "gen_recharge_id", "gen_product_id",
    "gen_supply_id", "gen_withdraw_id", "format_usdt", "format_duration",
    "escape_html", "safe_float",
    "User", "Product", "Order", "Recharge", "Admin", "Channel",
    "PointRecord", "SupplyPost", "StockItem", "AuditLog",
    "Grabber", "GrabCommission", "Withdrawal", "GrabAppeal",
    "SUPPLY_CHANNELS", "STOCK_TYPES", "STOCK_STATUS",
]
