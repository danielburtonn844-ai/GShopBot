<div align="center">

# G Shop Bot

**Telegram 自助报单 + 积分商城 + 抢单派单机器人**

版本 `v2.8.3` · Python 3.10+ · SQLite · python-telegram-bot 22.8

[![CI](https://github.com/danielburtonn844-ai/GShopBot/actions/workflows/ci.yml/badge.svg)](https://github.com/danielburtonn844-ai/GShopBot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue.svg)](https://www.python.org/)

<br>

作者 **[ @fenghaogou ](https://t.me/fenghaogou)** &nbsp;·&nbsp; 频道 **[ @TvT_GG ](https://t.me/TvT_GG)**

</div>

---

## 这是什么

G Shop Bot 在 Telegram 上提供自助售货和派单服务。普通商品由机器人自动发货。开启派单后，机器人会将报单需求匿名发到接单群，接单员抢单并回单赚取佣金，管理员审核提现并人工打款。

支持 **USDT 四通道充值**（OkPay / KKPay / TRON TRC20 / TON 冷钱包）、**库存池一件一卖**、**匿名派单防偷老板**、**佣金冻结与提现风控**。

---

## 功能总览

### 买家端

- 商品购买：分类、搜索、自动发货、库存/限购/售罄处理
- 库存池一件一卖：文字 / 图片 / 文件 / 图册四种格式，原子售卖不超卖，发货失败自动回滚退款
- 报单类订单不占库存。提交后通知管理员，开启派单并配置接单群后还会自动派到群内
- USDT 充值四通道
  - OkPay / KKPay 支付平台轮询到账
  - TRON TRC20 冷钱包：无 memo，用 `0.001~0.999` 唯一金额尾数识别订单
  - TON 冷钱包：`memo = 充值单号`，45 秒链上轮询自动入账
- 我的订单：状态筛选、详情、催单、回单内容查看
- 余额 / 充值记录 / 个人中心 / 帮助 / 供需大厅
- 强制关注频道（未关注无法使用）、维护模式

### 接单员端

- 群内抢单：匿名派单卡片一键抢，`UPDATE ... WHERE grab_status='waiting'` 原子操作，并发不双抢
- 深链回单：抢中自动推回单卡，文字/图片/文件任意类型直接发，富文本原样进订单
- 我的钱包：可提余额 / 冻结中 / 累计佣金，全程「积分 ≈ U」双口径
- 申请提现：一行发送 `积分 OK钱包ID`，不绑定任何账号，按汇率自动换算 USDT
- 专属入群链接：一次性邀请链接（`member_limit=1`），本人进群即作废，他人冒用自动踢出
- 进行中 / 完单记录 / 接单排行 / 我的申诉
- 退群自动停权，回群后联系管理员恢复

### 管理端

- **接单管理**：接单员建档发编号、四态管理（在岗/请假/停权/黑名单）、业绩卡、入群状态、一键重发链接
- **抢单监控**：待抢/进行中/已完单筛选，超时手动释放重派
- **佣金台账**：冻结中 / 已解冻明细，手动解冻
- **提现审核**时，管理员按显示的 USDT 金额和收款 ID 在 OK 钱包人工打款，再点击「通过（已打款）」并填写或跳过 txid。拒绝申请会自动退回积分
- **申诉裁定**：支持（自动清冷静期）/ 驳回
- **抢单设置**：总开关、接单群 ID、佣金比例、冻结小时、回单时限、预警分钟、抢单冷却、冷静期、最大重派、最低提现、积分兑 U 汇率、自动解冻、管理员通报 —— 全部在线改立即生效
- 商品管理 / 库存池管理 / 订单管理 / 用户管理 / 充值审核
- 💳 支付设置：四渠道独立开关、冷钱包地址与 API Key 在线修改、统一单笔限额
- 管理员管理、频道管理、系统设置、广播、财务概览、操作日志、数据备份

### 自动化任务

| 任务 | 频率 |
|---|---|
| 支付平台轮询（OkPay / KKPay） | 60 秒 |
| 链上轮询（TRON / TON） | 45 秒 |
| 抢单时效三件套（超时释放重派 / 超时预警 / 佣金解冻） | 60 秒 |
| 经营日报（今日与累计） | 默认 08:05，小时由 `daily_task_hour` 设置 |
| 自动备份（默认保留最近 7 份） | 04:30，启动时补做最近一次遗漏的备份 |
| 事件循环心跳 | 30 秒 |

---

## 快速开始

### 1. 环境要求

```
Python 3.10+
SQLite 3
```

### 2. 安装

```bash
git clone https://github.com/danielburtonn844-ai/GShopBot.git
cd GShopBot
python3 -m venv venv
venv/bin/pip install --require-hashes -r requirements.lock   # 运行时依赖
```

### 3. 配置

```bash
cp .env.example .env
vim .env
```

| 变量 | 说明 |
|---|---|
| `BOT_TOKEN` | Telegram Bot Token，从 [@BotFather](https://t.me/BotFather) 获取 |
| `ADMIN_ID` | 你的 Telegram 数字 ID，给 [@userinfobot](https://t.me/userinfobot) 发一条消息可查 |
| `OKPAY_ID` / `OKPAY_TOKEN` | OkPay 商户号与密钥，不用可留空 |
| `KKPAY_ID` / `KKPAY_TOKEN` | KKPay 商户号与密钥，不用可留空 |
| `SHOP_DB_PATH` | 可选，自定义数据库路径，默认 `data/shop.db` |
| `BACKUP_DIR` | 可选，自动备份目录，默认项目下的 `backups` |
| `BACKUP_KEEP` | 可选，自动备份保留份数，默认 `7` |
| `LOG_DIR` | 可选，自定义日志目录，默认 `logs` |

冷钱包地址、链 API Key、渠道开关、单笔限额 **不在 `.env`**，在管理面板「💳 支付设置」里在线配置，存数据库 `settings` 表。

### 4. 跑测试

```bash
source venv/bin/activate
python3 -m pip install pytest
python3 -m pytest                        # 所有离线回归（推荐）

# 或逐个跑（都在 tests/ 下，从仓库根执行）
python3 tests/test_bot_full.py            # 业务全链路自检，7231 项
python3 tests/verify_issues.py            # 缺陷回归，51 项
python3 tests/test_extra.py               # 分支补强，85 项
python3 tests/test_coverage_boost.py      # 深度覆盖，75 项
python3 tests/test_p2_fixes.py            # v2.7.1 P2 批次回归，61 项
python3 tests/test_v281_fixes.py          # v2.8.1 批次回归，56 项
python3 -m pytest tests/test_p2_9_money.py # Decimal 金额精度，13 项
python3 tests/test_version_consistency.py # 版本号单一源，15 项
python3 tests/test_cov_deep.py            # 深度覆盖套件 1，199 项
python3 tests/test_cov_deep2.py           # 深度覆盖套件 2，173 项
python3 tests/test_cov_deep3.py           # 深度覆盖套件 3，183 项
python3 tests/bench_concurrency.py        # 并发压测，10 项（多线程真实竞争）
```

`python -m pytest` 会收集原生用例，并通过 `tests/test_suites.py` 在独立子进程中运行旧脚本。测试使用临时 SQLite 数据库和模拟接口。

以下命令可复现 CI 的覆盖率检查，门限为 85%。

```bash
pip install 'coverage>=7.10.6'
coverage erase
coverage run -m pytest
coverage combine
coverage report --fail-under=85 --skip-covered
```

`python3 tests/bench_pages.py` 会生成一份模拟数据库，输出页面和广播用户遍历的中位耗时及 SQL 次数。

静态检查：

```bash
pip install ruff mypy
ruff check main.py gshop tests                 # 零告警
mypy gshop main.py                             # 普通模式零错误
mypy gshop main.py --strict \
  --disable-error-code=no-untyped-def \
  --disable-error-code=no-untyped-call \
  --disable-error-code=type-arg                 # 只卡真缺陷类别
```

依赖安装走哈希锁文件（供应链防护）：

```bash
pip install --require-hashes -r requirements.lock
```

### 5. 启动

```bash
venv/bin/python3 main.py
```

首次启动会自动建表。启动后请在 Telegram 私聊机器人发送 `/start`，确认能收到主菜单。

> ⚠️ 一个 Bot Token 只能跑一个轮询实例，多开会导致 Telegram 报 `Conflict`。

### 6. 部署为服务

```ini
# /etc/systemd/system/gshopbot.service
[Unit]
Description=G Shop Bot
After=network.target

[Service]
Type=simple
WorkingDirectory=/path/to/GShopBot
ExecStart=/path/to/GShopBot/venv/bin/python3 /path/to/GShopBot/main.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now gshopbot
```

使用 Docker 时，给数据库、备份和日志各挂载一个持久卷。

```bash
docker build -t gshopbot .
docker run -d --name gshopbot --env-file .env --restart unless-stopped \
  --stop-timeout 30 --log-driver local \
  -v gshop-data:/app/data -v gshop-backups:/app/backups -v gshop-logs:/app/logs \
  gshopbot
```

### 7. 运行状态与停机

Docker 每 30 秒执行一次 `python -m gshop.healthcheck`。容器默认读取 `/app/data/.health`，可以用环境变量 `HEALTH_FILE` 覆盖。文件缺失、为空、修改时间在未来或超过 90 秒未更新时，检查返回失败。启动宽限期为 30 秒，连续 3 次失败后 Docker 标记容器为 `unhealthy`。如需自动重启，请在部署平台单独配置。心跳只反映事件循环是否在运行，Telegram 和支付渠道的连通性需要单独确认。

正常停机时，机器人会唤醒正在等待的定时任务，在 Telegram 客户端关闭前为当前工作及其派生的通知、广播共留出 10 秒，超时后请求取消剩余任务。

### 8. 校验备份与恢复

自动备份每天在东八区 04:30 执行。若启动时发现最近一次备份缺失，会补做一次。新快照校验通过后才发布并轮换旧文件，磁盘应能同时容纳保留的快照和一份新快照。结构升级前生成的快照保存在数据库同级的 `backups/`，独立于日常轮换。

下例使用自动备份文件。管理面板下载的手动备份也可用同样的命令。

```bash
venv/bin/python -m gshop.restore verify backups/shop_20261231_043000_000.db
venv/bin/python -m gshop.restore restore backups/shop_20261231_043000_000.db data/recovered.db
```

校验会检查 SQLite 完整性和 GShopBot 的核心表结构。恢复目标必须是全新路径。准备切换时先停止机器人，再把 `SHOP_DB_PATH` 指向校验过的副本，并保留原库用于核对。备份生成后的充值、订单和库存变更需要单独核对。

---

## 抢单派单模块开通

1. **建接单群**：新建一个私密群，把机器人拉进去并设为 **管理员**（必须是管理员，否则收不到群成员变动，退群停权 / 专属链接 / 进群识别全部失效）
2. 机器人入群后，管理员需在通知中核对群名和群 ID，点击「**设为本群**」或「**换到这个群**」。确认后系统会保存群 ID 并打开派单总开关。
3. 如果没有收到通知，可在「接单管理 → 抢单设置」手动填写**接单群 ID**（负数）并打开**派单总开关**。
4. **调设置**：管理面板 → 🥷 接单管理 → ⚙️ 抢单设置
5. **加接单员**：管理面板 → 🥷 接单管理 → 接单员管理，输入对方 TG 数字 ID，系统自动发编号 `#0001` 起，并推三连提示（欢迎卡 + 专属链接卡 + 接单须知）

此后全自动：买家报单 → 匿名卡片派到接单群 → 接单员抢单 → 私聊回单 → 买家收到 → 佣金冻结到期自动进可提余额。

---

## 项目结构

单向依赖，无循环引用。数据层与回调分发已按领域拆分，gshop/ 单文件最大 1507 行（shop_service.py）。

```
main.py                     唯一入口（装配 + 接单群成员监听），不要运行其他任何 .py
gshop/
├── db/                     数据层（v2.6.4 从 2639 行 God Class 拆出）
│   ├── base.py             常量与工具函数（时区 / 单号 / 格式化 / 状态字典）
│   ├── schema.py           全部 dataclass（纯数据，无业务逻辑）
│   ├── __init__.py         Database 门面 = 12 个 mixin 组合
│   └── mixins/
│       ├── core.py         连接 / 事务 / 建表 / 迁移
│       ├── user.py         用户
│       ├── product.py      商品
│       ├── order.py        订单
│       ├── recharge.py     充值单与链上防重
│       ├── admin.py        管理员
│       ├── channel.py      频道
│       ├── setting.py      设置项
│       ├── point.py        积分流水与操作日志
│       ├── supply.py       付费供需
│       ├── stock.py        库存池与到货提醒
│       └── grab.py         抢单派单（接单员/佣金/提现/申诉）
├── constants.py            状态常量（OrderStatus / GrabStatus / WithdrawalStatus / SupplyStatus）
├── money.py                Decimal 金额工具（to_dec / q2 / usdt_from_points / fmt_usdt）
├── logging_setup.py        结构化 JSON 日志 + request_id 上下文 + log_event
├── singleton.py            flock 单实例锁 + 心跳文件
├── healthcheck.py          Docker 心跳时效检查
├── version.py              版本号读取（唯一来源：仓库根 VERSION）
├── models.py               兼容层：转导出 db 包，所有 `from .models import ...` 照旧
├── handlers_callback.py    回调总入口（78 行：建档 → 清状态 → 权限闸门 → 分发）
├── cb_user.py              用户端：主菜单 / 商品 / 购买 / 订单 / 充值
├── cb_supply.py            付费供需：大厅 / 发布向导 / 管理端开关与审核
├── cb_admin.py             管理端：上架向导 / 商品 / 订单 / 用户 / 设置
├── cb_grab.py              抢单派单：群内抢单 / 接单员 / 提现 / 申诉
├── runtime.py              运行时单例装配间（db / service / stock / supply / grab / VERSION）
├── ui.py                   键盘构造、HTML 转义、安全发送、输入状态管理
├── richtext.py             富文本 + 星耀高级会员表情库（A/B 两套 200+ 枚）
├── handlers_command.py     /start /admin /grabber、抢单深链落地页、全局错误兜底
├── handlers_message.py     输入状态机 + 接单员回单 + 管理员引用回单 + 补货向导
├── pages_user.py           用户端页面
├── pages_supply.py         供需页面
├── pages_admin.py          管理端页面
├── pages_stock.py          库存池页面
├── pages_grabber.py        接单员页面
├── shop_service.py         商城核心（购买 / 退款 / 充值 / 冷钱包 / 广播）
├── grab_service.py         抢单派单核心（匿名派单 / 原子抢单 / 佣金结算 / 提现 / 风控）
├── stock_service.py        库存池（补货 / 原子售卖 / 失败回滚 / 到货提醒）
├── supply_service.py       供需大厅
├── chain_watch.py          TRON / TON 链上只读 API + 地址校验
├── okpay.py / kkpay.py     支付渠道
├── jobs.py                 后台任务（支付轮询 / 链上轮询 / 抢单时效 / 日报 / 备份）
└── backup.py               SQLite 快照、完整性校验与备份保留
data/
└── shop.db                 数据库（自动生成，已 gitignore）

tests/                      离线测试与性能基准
├── test_suites.py          通过 pytest 在子进程运行 10 套旧脚本
├── test_bot_full.py        业务全链路自检（7231 断言）
├── verify_issues.py        缺陷回归（51 断言：佣金竞态 / 链上分页 / 更新订阅 / 金额精度 / 尾数唯一性 / TON 协议 / 补账 / 退款快照 / concurrent_updates 位置）
├── test_extra.py           分支补强（85 断言：UI 降级 / 欢迎图媒体切换 / 供需定价 / 地址校验 / 门面完整性）
├── test_coverage_boost.py  深度覆盖（75 断言：供需全流程 / 抢单回调 / 后台任务 / 链上异常 / 状态机）
├── test_p2_fixes.py        v2.7.1 P2 批次回归（61 断言）
├── test_v281_fixes.py      v2.8.1 批次回归（56 断言）
├── test_p2_9_money.py      Decimal 金额精度（13 断言，pytest 原生）
├── test_version_consistency.py  版本号单一源（15 断言）
├── test_cov_deep.py        深度覆盖套件 1（199 断言：金额 / 日志 / 富文本 / 支付 / 命令）
├── test_cov_deep2.py       深度覆盖套件 2（173 断言：供需 / 库存 / 回调 / 页面）
├── test_cov_deep3.py       深度覆盖套件 3（183 项，含心跳、启动及停机）
├── bench_concurrency.py    并发压测（10 项：多线程抢单 / 并发解冻 / 尾数唯一 / 提现并发 / 吞吐）
├── bench_pages.py          页渲染、设置读取和广播用户遍历基准
└── conftest.py             原生用例数据库隔离与测试收集配置
requirements.lock           运行期依赖哈希锁（9 wheel 全 sha256，唯一依赖来源）
Dockerfile                  单阶段 python:3.12-slim + HEALTHCHECK
.github/workflows/ci.yml    CI 执行静态检查、离线回归和并发压测（Python 3.10/3.11/3.12）
pyproject.toml              项目元数据 + ruff + mypy + pytest + coverage 配置
```

---

## 技术要点

| 项 | 说明 |
|---|---|
| 金额精度 | 积分换算、提现汇率、限额校验全程 `Decimal`；提现用 `ROUND_HALF_UP` |
| 资金安全 | 余额变动在事务内；佣金解冻、提现审核、回单均走 CAS，并发不会重复入账 |
| 并发抢单 | `UPDATE ... WHERE grab_status='waiting'` 条件更新，无锁原子 |
| 链上幂等 | `chain_txids` 以 txid 为主键，重复轮询不重复加分 |
| 增量扫描 | 游标持久化，TronGrid 按 `meta.fingerprint` 翻页，历史超单页也不漏单 |
| 尾数识别 | TRON 无 memo，用 `0.001~0.999` 唯一尾数匹配，池 999 个，占满拒单 |
| 地址校验 | TRON Base58Check、TON friendly CRC16，不合法拒存 |
| 连接复用 | 每线程一条持久 SQLite 连接，WAL 只设一次；1000 次读写 14 → 249 次/秒 |
| 媒体感知更新 | `send_or_edit` 按消息当前媒体选择编辑方式，主界面欢迎图切换不丢 |
| 防偷老板 | 匿名派单卡片不含买家信息，群内只显示接单员编号 |
| 单实例保护 | `flock` 默认锁定 `data/gshop.lock`，防止共享该锁文件的多个实例同时运行 |
| 迁移安全网 | 启动读 `PRAGMA user_version`，库版本高于程序则拒绝启动并提示 |
| 依赖锁定 | `requirements.lock` 9 个 wheel 全 sha256，CI 走 `--require-hashes` |
| 静态检查 | `mypy` 普通模式 0 错误；`--strict` 只卡真缺陷类别，同样 0 条 |

历史缺陷与对应的修复方式见 [CHANGELOG](CHANGELOG.md)。

---

## 注意事项

1. **群聊功能需关闭 Group Privacy**
   `@BotFather` → `/mybots` → 你的 bot → Bot Settings → Group Privacy → **Turn off**
   否则机器人收不到群内普通消息，抢单按钮和群命令都失效。

2. **高级会员表情**需机器人 owner 账号有 Telegram Premium，否则自动降级为普通 emoji，消息仍能正常发送。

3. **数据备份**。自动快照保存在 `backups/`，手动快照从管理面板下载。使用 Docker 时可挂载 `/app/backups`，使自动备份在重建容器后仍可读取。若在命令行备份正在运行的数据库，请使用 `sqlite3 .backup` 把已提交的 WAL 数据纳入快照。

4. **首次部署**需在管理面板「💳 支付设置」填入你自己的 TRON / TON 收款地址并打开对应渠道开关。链 API Key 不填则走公共免费额度，量大时申请自有 Key。

---

## 许可

[MIT License](LICENSE) — 可自由使用、修改、分发，保留版权声明即可。

---

<div align="center">

**作者 [ @fenghaogou ](https://t.me/fenghaogou)** &nbsp;·&nbsp; **频道 [ @TvT_GG ](https://t.me/TvT_GG)**

</div>
