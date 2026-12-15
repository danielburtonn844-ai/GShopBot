"""消息处理（v2.4.0 模块化拆分）：文本输入状态机 + 管理员引用回复回单 + 补货向导。

输入状态一览：
  用户端：rc_custom（自定义充值金额）/ submit_info:{pid}（报单提交信息）/
          sup_text / sup_photo（供需向导）/ search:{kind}（商品搜索）
  管理端：padd_*（上架向导）/ pedit:{pid}:{field}（改字段）/ oc:{oid}（回单）/
          uadd:/usub:/usearch/admadd/chadd/sr/smin/sw（系统设置）/
          sup_cat_add / sup_chid / sup_set:*（供需配置）/ osearch（订单搜索）/
          pcatadd（商品分类）/ restock:{pid}（库存池补货，支持图册聚合）
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
from typing import Any

from telegram import Update
from telegram.ext import ContextTypes

from .chain_watch import validate_chain_address
from .pages_admin import (
    _GRAB_SETTING_ITEMS,
    page_admin_admins,
    page_admin_channels,
    page_admin_grab_settings,
    page_admin_grab_withdrawals,
    page_admin_grabber_detail,
    page_admin_payment,
    page_admin_pcats,
    page_admin_pedit,
    page_admin_settings,
    page_admin_user_detail,
)
from .pages_grabber import page_grab_withdraw
from .pages_stock import restock_keyboard
from .pages_supply import page_admin_supply, page_admin_supply_cats, page_admin_supply_price, page_supply_preview
from .pages_user import page_recharge_confirm, page_search_results
from .richtext import rich_from_message
from .runtime import db, grab, service, stock
from .shop_service import BUY_FAIL_REASONS
from .tasks import spawn
from .ui import audit, clear_state, h, kb, order_status_text, summarize_message, ud

logger = logging.getLogger(__name__)

# 图册聚合防抖秒数：同一条多图消息会拆成多条 update 陆续到达，等最后一张到了再入库
ALBUM_DEBOUNCE = 1.0

# v2.7.0（审计 N-P0-4）：商品可编辑字段白名单 + 数值区间/类型约束。
# 旧实现把 state 里的字段名直接 setattr 到 Product 上，理论上可写入任意属性；
# 数值字段也只做 int() 转换，负数/0 价格、超限库存都能落库。
# 这里把「允许改哪些字段」和「每个数值字段的合法区间」全部收在一处。
_EDITABLE_PRODUCT_FIELDS: dict[str, tuple[str, int, int]] = {
    # 字段名 -> (类型, 最小值, 最大值)
    "name": ("str", 1, 64),
    "description": ("str", 0, 2000),
    "category": ("str", 0, 32),
    "auto_delivery": ("str", 0, 4000),
    "points": ("int", 1, 10_000_000),
    "stock": ("int", -1, 10_000_000),
    "limit_per_user": ("int", 0, 100_000),
}


def _parse_product_field(field_name: str, text: str) -> tuple[object, str | None]:
    """校验并转换一个商品字段值。返回 (值, 错误提示)，错误提示为 None 表示合法。"""
    meta = _EDITABLE_PRODUCT_FIELDS.get(field_name)
    if not meta:
        return None, "❌ 该字段不可编辑"
    kind, lo, hi = meta
    raw = (text or "").strip()
    if kind == "str":
        if len(raw) < lo:
            return None, "❌ 内容不能为空"
        if len(raw) > hi:
            return None, f"❌ 内容过长（最多 {hi} 字）"
        return raw, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, "❌ 请输入整数"
    if value < lo or value > hi:
        return None, f"❌ 取值范围 {lo} ~ {hi}"
    return value, None


def _parse_finite_float(text: str) -> float | None:
    """解析有限浮点数：拒绝 nan / inf / 1e400 这类会让金额校验失效的输入。"""
    try:
        value = float((text or "").strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


async def _album_commit_later(bot, chat_id: int, user_data: dict, pid: str, mgid: str, version: int, admin_id: int) -> None:
    """图册防抖入库：等待 ALBUM_DEBOUNCE 秒后，若缓冲未被新图刷新则聚合成一件入库。"""
    await asyncio.sleep(ALBUM_DEBOUNCE)
    payload = user_data.get("payload") or {}
    buf = payload.get("album")
    if not buf or buf.get("mgid") != mgid or buf.get("version") != version:
        return  # 期间又有同组新图到达 / 已被其它路径（完成补货）flush
    if stock.flush_album_buffer(payload, pid, admin_id):
        added = int(payload.get("added", 0) or 0)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"🖼 图册已入库为 <b>1 件</b>（{len(buf['file_ids'])} 张）\n"
                    f"本次共入库 <code>{added}</code> 件"
                ),
                parse_mode="HTML",
                reply_markup=restock_keyboard(pid),
            )
        except Exception as exc:
            logger.warning("图册入库回执发送失败：%s", exc)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Message entry point: dispatch to one branch group (audit P2-3).

    The original 900+ line body is split into _handle_* groups; each
    returns True when it already answered the update.
    """
    if not update.effective_user or not update.message:
        return
    uid = update.effective_user.id
    message = update.message
    text = (message.text or message.caption or "").strip()
    photo_id = message.photo[-1].file_id if message.photo else ""
    state = ud(context).get("state", "")

    args = (update, context, uid, message, text, photo_id, state)
    if await _handle_admin_quote(*args):
        return
    if not state:
        return
    for fn in _STATE_HANDLERS:
        if await fn(*args):
            return
    clear_state(context)


async def _handle_admin_quote(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_admin_quote. True means the update was handled."""
    # ---------- 管理员「引用回复」订单通知消息 → 直接回单 ----------
    replied = message.reply_to_message
    if replied and db.is_admin(uid):
        oid = db.get_order_id_by_notification(message.chat_id, replied.message_id)
        if oid:
            order = db.get_order(oid)
            if not order:
                await message.reply_text("❌ 该订单不存在", reply_markup=kb([[("📋 订单管理", "a:order")]]))
                return True
            if order.status not in ("pending", "processing"):
                await message.reply_text(
                    f"⚠️ 订单 <code>{oid}</code> 已是「{order_status_text(order.status)}」状态，无需回单",
                    parse_mode="HTML",
                    reply_markup=kb([[("📄 订单详情", f"a:od:{oid}")]]),
                )
                return True
            summary = summarize_message(message)
            done = service.complete_order(oid, summary, uid)
            if done:
                audit(uid, "回单", f"订单 {oid}（引用快捷回单）")
                await service.notify_user_order_completed(done, copy_from=(message.chat_id, message.message_id))
                await message.reply_text(
                    f"✅ 订单 <code>{oid}</code> 已完成\n回单已发送给用户",
                    parse_mode="HTML",
                    reply_markup=kb([[("📄 订单详情", f"a:od:{oid}")], [("📋 订单管理", "a:order")]]),
                )
            else:
                await message.reply_text("❌ 回单失败，请重试")
            return True
    return False

async def _handle_user_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_user_states. True means the update was handled."""
    # ---------- 自定义充值金额 ----------
    if state == "rc_custom":
        clear_state(context)
        amount = _parse_finite_float(text)
        if amount is None:
            await message.reply_text("❌ 请输入有效数字", reply_markup=kb([[("⬅️ 返回", "m:recharge")]]))
            return True
        # 限额统一走业务层校验（最低/最高都拦）
        err = service.validate_recharge_amount(amount)
        if err:
            await message.reply_text(err, reply_markup=kb([[("⬅️ 返回", "m:recharge")]]), parse_mode="HTML")
            return True
        t, keyboard = page_recharge_confirm(amount)
        await message.reply_text(t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 商品搜索（v2.4.0） ----------
    if state.startswith("search:"):
        kind = state.split(":", 1)[1]
        clear_state(context)
        keyword = text[:30]
        if not keyword:
            await message.reply_text(
                "❌ 请输入文字关键词",
                reply_markup=kb([[("⬅️ 返回列表", "m:shop" if kind == "product" else "m:report")]]),
            )
            return True
        # 30 个汉字可能超过 Telegram 的 64 字节回调限制。每位用户仅保留最近一次搜索。
        search_id = secrets.token_hex(6)
        ud(context)["catalog_search"] = (kind, search_id, keyword)
        t, keyboard = page_search_results(uid, kind, keyword, search_id=search_id)
        await message.reply_text(t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 报单类：用户提交所需信息（必填步骤，任意消息类型） ----------
    if state.startswith("submit_info:"):
        pid = state.split(":", 1)[1]
        summary = summarize_message(message)
        order, reason = service.create_order(uid, pid, note=summary)
        if not order:
            clear_state(context)
            text = f"❌ 下单失败：{BUY_FAIL_REASONS.get(reason or '', '未知原因')}"
            buttons = []
            if reason == "points":
                buttons.append([("💰 去充值", "m:recharge")])
            buttons.append([("⬅️ 返回商品", f"d:{pid}")])
            await message.reply_text(text, reply_markup=kb(buttons), parse_mode="HTML")
            return True
        clear_state(context)
        # 管理员通知里带上订单信息，并把用户提交信息的原始消息一并转过去
        await service.notify_admins_new_order(order, copy_from=(message.chat_id, message.message_id))
        # v2.6.0：报单内容自动派到接单群（商品走库存池自动发货，不派单）；
        # 匿名卡片不含买家信息，接单员抢单后深链回机器人回单
        if grab.enabled():
            spawn(grab.dispatch_order(order), name="grab.dispatch")
        text = (
            f"✅ <b>报单成功</b>\n\n"
            f"订单号：<code>{order.id}</code>\n"
            f"状态：⏳ 待处理\n\n"
            f"📎 您提交的信息已随订单发给管理员\n"
            f"管理员处理完成后会第一时间通知您，可在「我的订单」中查看进度和回单"
        )
        await message.reply_text(
            text,
            parse_mode="HTML",
            reply_markup=kb([[("📋 我的订单", "m:orders")], [("🏠 主菜单", "m:root")]]),
        )
        return True
    return False

async def _handle_grab_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_grab_states. True means the update was handled."""
    # ---------- 接单员回单（任意消息类型，原样转给买家） ----------
    if state.startswith("gbreply:"):
        oid = state.split(":", 1)[1]
        # 只认本人抢中的进行中单
        order = db.get_order(oid)
        if not order or order.grab_status != "grabbed" or order.grabber_id != uid:
            clear_state(context)
            await message.reply_text(
                "⚠️ 这单不在你手上或已超时释放",
                reply_markup=kb([[("🥷 接单员中心", "gb:m")]]),
            )
            return True
        clear_state(context)
        # 回单正文：优先富文本（接单员排的加粗/表情原样进订单），附消息类型摘要
        plain, html_text = rich_from_message(message)
        summary = summarize_message(message)
        reply_html = html_text or h(summary)
        done, err = grab.complete_by_grabber(oid, uid, reply_html)
        if not done:
            await message.reply_text(
                f"❌ 回单失败：{h(err or '未知原因')}",
                parse_mode="HTML",
                reply_markup=kb([[("🥷 接单员中心", "gb:m")]]),
            )
            return True
        await grab.after_grabber_complete(done, uid, copy_from=(message.chat_id, message.message_id))
        await message.reply_text(
            f"✅ <b>回单成功</b>\n\n订单 <code>#{oid}</code> 已完成，佣金结算中",
            parse_mode="HTML",
            reply_markup=kb([[("🥷 接单员中心", "gb:m")], [("💰 我的钱包", "gb:money")]]),
        )
        return True

    # ---------- 接单员提现申请（积分 OK钱包ID，自动换算U） ----------
    if state == "gbwd":
        clear_state(context)
        parts = text.split(maxsplit=1)
        if len(parts) != 2 or not parts[0].isdigit():
            await message.reply_text(
                "❌ 格式不对，请发送：<code>积分 OK钱包ID</code>\n"
                f"例：<code>500 12345678</code>（500 积分 ≈ {grab.points_to_usdt(500):.2f} U，打到 OK 钱包 12345678）",
                parse_mode="HTML",
                reply_markup=kb([[("✍️ 重新填写", "gb:wdnew")], [("⬅️ 返回", "gb:wd")]]),
            )
            return True
        w, err = grab.apply_withdrawal(uid, int(parts[0]), parts[1])
        if not w:
            t, keyboard = page_grab_withdraw(uid)
            await message.reply_text(
                f"❌ {h(err)}\n\n" + t, parse_mode="HTML", reply_markup=keyboard
            )
            return True
        await grab.notify_admins_withdrawal(w)
        await message.reply_text(
            f"✅ <b>提现申请已提交</b>\n\n"
            f"单号：<code>{w.id}</code>\n"
            f"提现积分：<code>{w.amount}</code>\n"
            f"自动换算：<b>{w.amount_usdt:.2f}</b> USDT\n"
            f"打款账户：OK钱包 <code>{h(w.address)}</code>\n\n"
            f"管理员按 <b>{w.amount_usdt:.2f} USDT</b> 人工打款到你的 OK 钱包，到账以 OK 钱包为准",
            parse_mode="HTML",
            reply_markup=kb([[("💰 我的钱包", "gb:money")], [("🥷 接单员中心", "gb:m")]]),
        )
        return True

    # ---------- 接单员申诉 ----------
    if state.startswith("gbappeal:"):
        oid = state.split(":", 1)[1]
        clear_state(context)
        appeal, err = grab.create_appeal(uid, oid, text)
        if not appeal:
            await message.reply_text(
                f"❌ {h(err)}",
                parse_mode="HTML",
                reply_markup=kb([[("🗣 我的申诉", "gb:aps")], [("🥷 接单员中心", "gb:m")]]),
            )
            return True
        await grab.notify_admins_appeal(appeal)
        await message.reply_text(
            f"✅ <b>申诉已提交</b>\n\n申诉号：<code>#{appeal.id}</code>\n管理员裁定后会私信通知你",
            parse_mode="HTML",
            reply_markup=kb([[("🗣 我的申诉", "gb:aps")], [("🥷 接单员中心", "gb:m")]]),
        )
        return True

    # ---------- 管理端：添加接单员 ----------
    if state == "gbadd":
        if not db.is_admin(uid):
            clear_state(context)
            return True
        clear_state(context)
        target = text.strip().lstrip("@")
        target_id = 0
        if target.isdigit():
            target_id = int(target)
        else:
            # 按 username 精确反查（SQL 索引查询，不受用户总量影响；
            # 原实现取前 500 用户线性比对，用户超 500 后新用户永远找不到）
            conn_row = db.get_user_by_username(target)
            if conn_row:
                target_id = conn_row.user_id
        if not target_id:
            await message.reply_text(
                "❌ 没找到这个用户。请确认对方已与机器人 /start 过，并直接发送其 TG 数字 ID。",
                reply_markup=kb([[("➕ 重新添加", "a:gbadd")], [("⬅️ 返回", "a:gbers")]]),
            )
            return True
        u = db.get_user(target_id)
        g, msg = grab.add_grabber(
            target_id,
            username=(u.username if u else "") or "",
            name=((u.first_name or "") + " " + (u.last_name or "")).strip() if u else "",
        )
        if not g:
            await message.reply_text(
                f"❌ {h(msg)}",
                parse_mode="HTML",
                reply_markup=kb([[("⬅️ 返回", "a:gbers")]]),
            )
            return True
        audit(uid, "添加接单员", g.display())
        if msg:
            await message.reply_text(
                f"ℹ️ {h(msg)}",
                parse_mode="HTML",
                reply_markup=kb([[("⚙️ 查看详情", f"a:gber:{g.user_id}")], [("⬅️ 返回", "a:gbers")]]),
            )
            return True
        # 三连提示：欢迎卡 + 专属入群链接卡 + 接单须知（v2.6.1）
        link_err = await grab.notify_grabber_welcome(g)
        if link_err:
            await message.reply_text(
                f"⚠️ 专属入群链接未生成：{h(link_err)}",
                parse_mode="HTML",
                reply_markup=kb([[("🔗 重发入群链接", f"a:gblink:{g.user_id}")], [("⚙️ 查看详情", f"a:gber:{g.user_id}")]]),
            )
        t, keyboard = page_admin_grabber_detail(g.user_id)
        await message.reply_text(
            f"✅ <b>接单员已建档</b>：{h(g.display())}\n\n" + t,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
        return True

    # ---------- 管理端：抢单设置数值/文本 ----------
    if state.startswith("gset:"):
        if not db.is_admin(uid):
            clear_state(context)
            return True
        key = state.split(":", 1)[1]
        meta = {k: (name, desc, kind) for k, name, desc, kind in _GRAB_SETTING_ITEMS}
        if key not in meta:
            clear_state(context)
            return True
        name, desc, kind = meta[key]
        clear_state(context)
        raw = text.strip()
        # val 在本函数里三种类型都用（float / str / int），显式声明为 Any：
        # 不声明的话 mypy 会按首次赋值推断成 float，后面的 `val = raw`
        # 与 `val.lstrip` 都会被报成类型错误。
        val: Any
        if kind == "num":
            try:
                val = _parse_finite_float(raw)
                if val is None or val < 0:
                    raise ValueError
                # 秒/分钟/次数用整数，小时与比例允许小数
                val = int(val) if key not in ("grab_timeout_hours", "grab_freeze_hours") else val
            except ValueError:
                await message.reply_text(
                    "❌ 请输入不小于 0 的数字",
                    reply_markup=kb([[("⬅️ 返回抢单设置", "a:gset")]]),
                )
                return True
        else:
            val = raw
            if key == "grab_chat_id" and val and not (val.lstrip("-").isdigit()):
                await message.reply_text(
                    "❌ 群 ID 格式不对，应为纯数字（负数），如 <code>-1001234567890</code>",
                    parse_mode="HTML",
                    reply_markup=kb([[("⬅️ 返回抢单设置", "a:gset")]]),
                )
                return True
        db.update_settings(**{key: val})
        audit(uid, "抢单设置", f"{name} → {val}")
        t, keyboard = page_admin_grab_settings()
        await message.reply_text(
            f"✅ <b>{h(name)}</b> 已更新为 <code>{h(str(val))}</code>\n\n" + t,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
        return True

    # ---------- 管理端：提现通过填 txid ----------
    if state.startswith("gbwdtx:"):
        if not db.is_admin(uid):
            clear_state(context)
            return True
        wid = state.split(":", 1)[1]
        clear_state(context)
        txid = "" if text.strip() in ("跳过", "-", "0") else text.strip()
        w = grab.approve_withdrawal(wid, uid, txid)
        if not w:
            await message.reply_text(
                "⚠️ 该提现单已被处理过",
                reply_markup=kb([[("⬅️ 返回提现审核", "a:gwds")]]),
            )
            return True
        audit(uid, "通过提现", f"{wid} · {w.amount}")
        usdt = w.amount_usdt or grab.points_to_usdt(w.amount)
        try:
            await context.bot.send_message(
                w.grabber_id,
                f"✅ <b>提现已打款到 OK 钱包</b>\n\n"
                f"单号：<code>{w.id}</code>\n"
                f"提现积分：<code>{w.amount}</code>\n"
                f"实收：<b>{usdt:.2f}</b> USDT → OK钱包 <code>{h(w.address)}</code>"
                + (f"\n凭证：<code>{h(txid)}</code>" if txid else "")
                + "\n\n请打开 OK 钱包查收，未到账请联系管理员",
                parse_mode="HTML",
            )
        except Exception:
            pass
        t, keyboard = page_admin_grab_withdrawals()
        await message.reply_text(
            f"✅ 提现 <code>{wid}</code> 已标记打款\n\n" + t,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
        return True
    return False

async def _handle_supply_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_supply_states. True means the update was handled."""
    # ---------- 供需发布向导：填写内容 ----------
    if state == "sup_text":
        payload = ud(context).get("payload")
        if not payload:
            clear_state(context)
            await message.reply_text("❌ 会话已过期，请重新开始", reply_markup=kb([[("✍️ 发布供需", "sup:new")]]))
            return True
        if not text:
            await message.reply_text("❌ 内容不能为空，请发送文字内容", reply_markup=kb([[("❌ 取消", "sup:cancel")]]))
            return True
        max_len = int(db.get_settings().get("supply_max_len", 600))
        if len(text) > max_len:
            await message.reply_text(
                f"❌ 内容超长：当前 {len(text)} 字，限制 {max_len} 字以内，请精简后重发",
                reply_markup=kb([[("❌ 取消", "sup:cancel")]]),
            )
            return True
        # 纯文本用于字数校验/列表摘要；HTML（含加粗/链接/高级会员表情）用于预览与发布展示
        plain, rich = rich_from_message(message)
        payload["content"] = plain or text
        payload["content_html"] = rich
        if photo_id:
            # 图文同发 → 无需附图步骤，直接预览
            payload["photo_file_id"] = photo_id
            ud(context)["state"] = "sup_preview"
            user = db.get_user(uid)
            t, keyboard = page_supply_preview(payload, user)
            await message.reply_text(t, reply_markup=keyboard, parse_mode="HTML")
            return True
        # 纯文字 → 给一个可选附图步骤
        ud(context)["state"] = "sup_photo"
        await message.reply_text(
            "🖼 <b>可选：为这条供需附一张图</b>\n\n"
            "直接发送图片即可（图片会随帖展示，无文字说明）；不需要就点「跳过」",
            parse_mode="HTML",
            reply_markup=kb([[("⏭ 跳过，直接预览", "sup:nophoto")], [("❌ 取消", "sup:cancel")]]),
        )
        return True

    # ---------- 供需发布向导：可选附图 ----------
    if state == "sup_photo":
        payload = ud(context).get("payload")
        if not payload:
            clear_state(context)
            await message.reply_text("❌ 会话已过期，请重新开始", reply_markup=kb([[("✍️ 发布供需", "sup:new")]]))
            return True
        if not photo_id:
            await message.reply_text(
                "❌ 请发送图片，或点击「跳过，直接预览」",
                reply_markup=kb([[("⏭ 跳过，直接预览", "sup:nophoto")], [("❌ 取消", "sup:cancel")]]),
            )
            return True
        payload["photo_file_id"] = photo_id
        ud(context)["state"] = "sup_preview"
        user = db.get_user(uid)
        t, keyboard = page_supply_preview(payload, user)
        await message.reply_text(t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # 以下均为管理员操作
    if not db.is_admin(uid):
        clear_state(context)
        return True

    # ---------- 库存池补货（v2.4.0）：发一条 = 补一件，图册自动聚合 ----------
    if state.startswith("restock:"):
        pid = state.split(":", 1)[1]
        payload = ud(context).setdefault("payload", {"added": 0, "album": None})
        p = db.get_product(pid)
        if not p or getattr(p, "delivery_mode", "fixed") != "pool":
            clear_state(context)
            await message.reply_text("❌ 商品不存在或已不是库存池模式", reply_markup=kb([[("⬅️ 返回", "a:pool")]]))
            return True

        mgid = getattr(message, "media_group_id", None)
        if mgid and message.photo:
            # 图册：同 media_group_id 的多张图聚合成一件，防抖等待最后一张
            buf = payload.get("album")
            if buf and buf.get("mgid") != mgid:
                # 上一组图册还没入库就来了新组：先把旧组入库
                stock.flush_album_buffer(payload, pid, uid)
                buf = None
            if not buf:
                buf = {"mgid": mgid, "file_ids": [], "caption": "", "version": 0}
                payload["album"] = buf
            buf["file_ids"].append(photo_id)
            cap = (message.caption or "").strip()
            if cap:
                buf["caption"] = cap
            buf["version"] += 1
            spawn(
                _album_commit_later(context.bot, message.chat_id, ud(context), pid, mgid, buf["version"], uid),
                name="stock.album_commit",
            )
            return True

        # 非图册消息：先把可能挂着的图册缓冲入库，再处理本条
        stock.flush_album_buffer(payload, pid, uid)
        item = stock.parse_message(message)
        if not item:
            await message.reply_text(
                "❌ 无法识别的内容，支持：文字 / 图片 / 文件 / 图册",
                reply_markup=restock_keyboard(pid),
            )
            return True
        added_item = stock.add_item(pid, item, uid)
        if not added_item:
            clear_state(context)
            await message.reply_text("❌ 入库失败，商品可能已被删除", reply_markup=kb([[("⬅️ 返回", "a:pool")]]))
            return True
        payload["added"] = int(payload.get("added", 0) or 0) + 1
        from .models import STOCK_TYPES
        mark = STOCK_TYPES.get(item["content_type"], item["content_type"])
        await message.reply_text(
            f"✅ 已入库 <b>编号 #{added_item.id}</b>（{mark}）· 本次共 <code>{payload['added']}</code> 件\n"
            f"现货总数：<code>{db.count_stock_items(pid, 'available')}</code> 件",
            parse_mode="HTML",
            reply_markup=restock_keyboard(pid),
        )
        return True
    return False

async def _handle_product_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_product_states. True means the update was handled."""
    # ---------- 上架商品向导 ----------
    if state == "padd_name":
        ud(context)["payload"]["name"] = text
        ud(context)["state"] = "padd_desc"
        await message.reply_text(
            "第 2 步：请输入商品介绍\n\n"
            "💡 介绍会展示在商品详情页。若是报单类商品，请在介绍里写清楚"
            "<b>需要用户提供哪些信息</b>（如：游戏ID、区服、账号截图），"
            "用户购买时会被要求按介绍提交这些信息\n\n"
            "📷 发送图片可同时设置商品图",
            parse_mode="HTML",
            reply_markup=kb([[("❌ 取消", "a:prod")]]),
        )
        return True

    if state == "padd_desc":
        ud(context)["payload"]["description"] = text
        if photo_id:
            ud(context)["payload"]["photo_file_id"] = photo_id
        ud(context)["state"] = "padd_points"
        await message.reply_text(
            "第 3 步：请输入价格（积分，正整数）\n\n💡 用户需充值积分后购买，例如 100",
            reply_markup=kb([[("❌ 取消", "a:prod")]]),
        )
        return True

    if state == "padd_points":
        points, err = _parse_product_field("points", text)
        if err:
            await message.reply_text(err, reply_markup=kb([[("❌ 取消", "a:prod")]]))
            return True
        ud(context)["payload"]["points"] = points
        ud(context)["state"] = "padd_kind"
        await message.reply_text(
            "第 4 步：请选择类型\n\n"
            "🛒 <b>商品</b>：用户付款后立即自动发货（固定内容或库存池，下一步选）\n"
            "📝 <b>报单</b>：用户付款时提交所需信息，管理员人工处理后回单（适合代办、查档等）",
            parse_mode="HTML",
            reply_markup=kb([[("🛒 商品（自动发货）", "padd_kind:product"), ("📝 报单（人工处理）", "padd_kind:report")]]),
        )
        return True

    if state == "padd_stock":
        stock_val, err = _parse_product_field("stock", text)
        if err:
            await message.reply_text(
                "❌ 请输入整数（-1 表示无限）", reply_markup=kb([[("❌ 取消", "a:prod")]])
            )
            return True
        ud(context)["payload"]["stock"] = stock_val
        ud(context)["state"] = "padd_limit"
        await message.reply_text(
            "第 6 步：请输入每人限购数量（0 表示不限）\n\n💡 限购按用户累计有效订单数计算，退款单不计入",
            reply_markup=kb([[("❌ 取消", "a:prod")]]),
        )
        return True

    if state == "padd_limit":
        limit, err = _parse_product_field("limit_per_user", text)
        if err:
            await message.reply_text("❌ 请输入非负整数", reply_markup=kb([[("❌ 取消", "a:prod")]]))
            return True
        ud(context)["payload"]["limit_per_user"] = limit
        payload = ud(context)["payload"]
        if payload.get("delivery_mode") == "pool":
            # 库存池模式：现货数由池子决定，无需固定库存与发货内容
            payload["stock"] = 0
            payload["auto_delivery"] = ""
            product = service.create_product(payload)
            clear_state(context)
            audit(uid, "上架商品", f"{product.name}（库存池）")
            await message.reply_text(
                f"✅ 上架成功\n\n名称：{h(product.name)}\n类型：商品（📦 库存池）\n"
                f"价格：<code>{product.points}</code> 积分\n\n"
                f"下一步：到「库存池」给 TA 补货，补多少卖多少",
                parse_mode="HTML",
                reply_markup=kb([[("➕ 立即补货", f"a:stkadd:{product.id}")], [("📦 商品管理", "a:prod")]]),
            )
            return True
        if payload.get("kind") == "product":
            ud(context)["state"] = "padd_auto"
            await message.reply_text(
                "第 7 步：请输入自动发货内容（用户购买后立即收到）\n\n💡 例如卡密、下载链接、教程内容；多个内容请提前写在一条消息里",
                reply_markup=kb([[("❌ 取消", "a:prod")]]),
            )
        else:
            product = service.create_product(payload)
            clear_state(context)
            audit(uid, "上架报单", product.name)
            await message.reply_text(
                f"✅ 上架成功\n\n名称：{h(product.name)}\n类型：报单（人工处理）\n价格：<code>{product.points}</code> 积分",
                parse_mode="HTML",
                reply_markup=kb([[("📦 商品管理", "a:prod")]]),
            )
        return True

    if state == "padd_auto":
        ud(context)["payload"]["auto_delivery"] = text
        product = service.create_product(ud(context)["payload"])
        clear_state(context)
        audit(uid, "上架商品", product.name)
        await message.reply_text(
            f"✅ 上架成功\n\n名称：{h(product.name)}\n类型：商品（自动发货）\n价格：<code>{product.points}</code> 积分",
            parse_mode="HTML",
            reply_markup=kb([[("📦 商品管理", "a:prod")]]),
        )
        return True

    # ---------- 编辑商品字段 ----------
    if state.startswith("pedit:"):
        _, pid, field_name = state.split(":", 2)
        p = db.get_product(pid)
        clear_state(context)
        if not p:
            await message.reply_text("❌ 商品不存在", reply_markup=kb([[("⬅️ 返回", "a:prod")]]))
            return True
        value, err = _parse_product_field(field_name, text)
        if err:
            await message.reply_text(err, reply_markup=kb([[("❌ 取消", f"a:pedit:{pid}")]]))
            return True
        setattr(p, field_name, value)
        if field_name == "description" and photo_id:
            p.photo_file_id = photo_id
        db.save_product(p)
        audit(uid, "改商品字段", f"{p.name}.{field_name}")
        t, keyboard = page_admin_pedit(pid)
        await message.reply_text("✅ 已更新\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True
    return False

async def _handle_admin_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_admin_states. True means the update was handled."""
    # ---------- 完成订单（回单，支持任意消息类型） ----------
    if state.startswith("oc:"):
        oid = state[3:]
        clear_state(context)
        order = db.get_order(oid)
        if not order or order.status not in ("pending", "processing"):
            await message.reply_text("❌ 订单不存在或已处理完毕", reply_markup=kb([[("⬅️ 返回", "a:order")]]))
            return True
        summary = summarize_message(message)
        done = service.complete_order(oid, summary, uid)
        if done:
            audit(uid, "回单", f"订单 {oid}")
            await service.notify_user_order_completed(done, copy_from=(message.chat_id, message.message_id))
            await message.reply_text(
                f"✅ 订单 <code>{oid}</code> 已完成，回单已发送给用户",
                parse_mode="HTML",
                reply_markup=kb([[("📋 订单管理", "a:order")]]),
            )
        else:
            await message.reply_text("❌ 完成失败")
        return True

    # ---------- 加/扣积分 ----------
    if state.startswith("uadd:") or state.startswith("usub:"):
        action, target = state.split(":", 1)
        target_uid = int(target)
        clear_state(context)
        try:
            amount = int(text)
            if amount <= 0 or amount > 100_000_000:
                raise ValueError
        except ValueError:
            await message.reply_text(
                "❌ 请输入正整数（上限 1 亿）", reply_markup=kb([[("⬅️ 返回", f"a:ud:{target_uid}")]])
            )
            return True
        delta = amount if action == "uadd" else -amount
        reason = "管理员加分" if action == "uadd" else "管理员减分"
        service.update_user_points(target_uid, delta, operator_id=uid, reason=reason)
        audit(uid, "加分" if action == "uadd" else "减分", f"用户 {target_uid} · {delta}")
        t, keyboard = page_admin_user_detail(target_uid)
        await message.reply_text("✅ 已更新\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 搜索用户 ----------
    if state == "usearch":
        clear_state(context)
        results = db.search_users(text, limit=10)
        if not results:
            await message.reply_text("🔍 未找到匹配用户", reply_markup=kb([[("⬅️ 返回", "a:user")]]))
            return True
        lines = [f"<b>🔍 搜索结果</b>（{len(results)} 条）", ""]
        buttons = []
        for u in results:
            ban = "🚫" if u.is_banned else "👤"
            lines.append(f"{ban} @{h(u.username or str(u.user_id))}  <code>{u.points}</code> 积分")
            buttons.append([(f"⚙️ @{u.username or u.user_id}", f"a:ud:{u.user_id}")])
        buttons.append([("⬅️ 返回", "a:user")])
        await message.reply_text("\n".join(lines), reply_markup=kb(buttons), parse_mode="HTML")
        return True

    # ---------- 搜索订单（v2.4.0） ----------
    if state == "osearch":
        clear_state(context)
        orders = db.search_orders(text, limit=15)
        if not orders:
            await message.reply_text("🔍 未找到匹配订单", reply_markup=kb([[("⬅️ 返回", "a:order")]]))
            return True
        lines = [f"<b>🔍 订单搜索</b>（{len(orders)} 条）", ""]
        buttons = []
        for o in orders:
            lines.append(f"{order_status_text(o.status)} <code>{o.id}</code> {h(o.product_name)} @{h(o.username or '-')}")
            buttons.append([(f"📄 {o.id}", f"a:od:{o.id}")])
        buttons.append([("⬅️ 返回", "a:order")])
        await message.reply_text("\n".join(lines), reply_markup=kb(buttons), parse_mode="HTML")
        return True

    # ---------- 添加管理员 ----------
    if state == "admadd":
        clear_state(context)
        try:
            new_admin = int(text)
        except ValueError:
            await message.reply_text("❌ 请输入数字 ID", reply_markup=kb([[("⬅️ 返回", "a:adm")]]))
            return True
        service.add_admin(new_admin, f"管理员{new_admin}")
        audit(uid, "添加管理员", str(new_admin))
        t, keyboard = page_admin_admins()
        await message.reply_text("✅ 已添加\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 添加频道 ----------
    if state == "chadd":
        clear_state(context)
        if not text:
            await message.reply_text("❌ 请输入频道用户名或 chat_id", reply_markup=kb([[("⬅️ 返回", "a:ch")]]))
            return True
        if text.startswith("@"):
            chat_id, username = text, text.lstrip("@")
        elif text.startswith("-100"):
            chat_id, username = text, ""
        else:
            chat_id, username = f"@{text}", text
        service.add_channel(chat_id=chat_id, title=username or chat_id, username=username, added_by=uid)
        audit(uid, "添加频道", chat_id)
        t, keyboard = page_admin_channels()
        await message.reply_text(
            "✅ 已添加\n\n⚠️ 请确保已将机器人设为该频道管理员，否则无法检测用户关注状态\n\n" + t,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
        return True
    return False

async def _handle_settings_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_settings_states. True means the update was handled."""
    # ---------- 积分比例 ----------
    if state == "sr":
        clear_state(context)
        try:
            rate = int(text)
            if rate <= 0:
                raise ValueError
        except ValueError:
            await message.reply_text("❌ 请输入正整数", reply_markup=kb([[("⬅️ 返回", "a:set")]]))
            return True
        db.update_settings(points_rate=rate)
        audit(uid, "改积分比例", f"1 USDT = {rate} 积分")
        t, keyboard = page_admin_settings()
        await message.reply_text("✅ 已更新\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 最低充值金额 ----------
    if state == "smin":
        clear_state(context)
        min_amount = _parse_finite_float(text)
        if min_amount is None or min_amount <= 0:
            await message.reply_text("❌ 请输入有效数字", reply_markup=kb([[("⬅️ 返回", "a:set")]]))
            return True
        db.update_settings(min_recharge_usdt=min_amount)
        audit(uid, "改最低充值", f"{min_amount} USDT")
        t, keyboard = page_admin_settings()
        await message.reply_text("✅ 已更新\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 支付设置（v2.5.0）：限额 / 冷钱包地址 / API Key ----------
    if state == "pay_limit":
        clear_state(context)
        parts = text.replace("，", " ").split()
        try:
            min_v = _parse_finite_float(parts[0])
            max_v = _parse_finite_float(parts[1]) if len(parts) > 1 else 0.0
            if min_v is None or max_v is None:
                raise ValueError
            if min_v <= 0 or max_v < 0 or (max_v > 0 and max_v < min_v):
                raise ValueError
        except (ValueError, IndexError):
            await message.reply_text(
                "❌ 格式错误，请输入：<code>最低 最高</code>（如 <code>1 500</code>，最高填 0 表示不限）",
                reply_markup=kb([[("⬅️ 返回", "a:pay")]]),
                parse_mode="HTML",
            )
            return True
        db.update_settings(min_recharge_usdt=min_v, max_recharge_usdt=max_v)
        audit(uid, "改充值限额", f"{min_v:g} ~ {max_v:g} USDT")
        t, keyboard = page_admin_payment()
        await message.reply_text("✅ 限额已更新\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    if state.startswith("pay_addr:"):
        clear_state(context)
        chain = state.split(":", 1)[1]  # trc20 / ton
        addr = text.strip()
        if not validate_chain_address(chain, addr):
            await message.reply_text(
                "❌ 地址格式不正确，未保存\n"
                + ("TRON 地址应为 T 开头 34 位" if chain == "trc20" else "TON 地址应为 EQ/UQ 开头 48 位"),
                reply_markup=kb([[("⬅️ 返回", "a:pay")]]),
            )
            return True
        key = "tron_wallet_address" if chain == "trc20" else "ton_wallet_address"
        db.update_settings(**{key: addr})
        audit(uid, "设置收款地址", f"{chain} {addr[:10]}…")
        t, keyboard = page_admin_payment()
        await message.reply_text("✅ 收款地址已保存\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    if state.startswith("pay_key:"):
        clear_state(context)
        chain = state.split(":", 1)[1]  # tron / ton
        api_key = "" if text.strip() == "0" else text.strip()[:100]
        key = "trongrid_api_key" if chain == "tron" else "toncenter_api_key"
        db.update_settings(**{key: api_key})
        audit(uid, "设置链上 API Key", f"{chain} {'已清除' if not api_key else '已设置'}")
        t, keyboard = page_admin_payment()
        await message.reply_text(
            ("✅ API Key 已清除\n\n" if not api_key else "✅ API Key 已保存\n\n") + t,
            reply_markup=keyboard, parse_mode="HTML",
        )
        return True

    # ---------- 欢迎语 / 欢迎图 ----------
    if state == "sw":
        clear_state(context)
        # 双写：纯文本做摘要/备份，HTML（含加粗/链接/高级会员表情）做前台展示
        plain, rich = rich_from_message(message)
        if photo_id:
            if text:
                db.update_settings(welcome_image=photo_id, welcome_text=plain or text, welcome_text_html=rich)
            else:
                db.update_settings(welcome_image=photo_id)
            audit(uid, "设置欢迎图", "")
            await message.reply_text("✅ 欢迎图（及文字）已设置", reply_markup=kb([[("⚙️ 系统设置", "a:set")]]))
        elif text:
            db.update_settings(welcome_text=plain or text, welcome_text_html=rich)
            audit(uid, "设置欢迎语", (plain or text)[:30])
            await message.reply_text("✅ 欢迎语已更新", reply_markup=kb([[("⚙️ 系统设置", "a:set")]]))
        else:
            await message.reply_text("❌ 请发送文字或图片", reply_markup=kb([[("⚙️ 系统设置", "a:set")]]))
        return True

    # ---------- 商品分类：添加 ----------
    if state == "pcatadd":
        clear_state(context)
        name = text.strip()
        s = db.get_settings()
        cats = list(s.get("product_categories") or [])
        if not name or len(name) > 12:
            await message.reply_text("❌ 分类名需为 1~12 字", reply_markup=kb([[("⬅️ 返回", "a:pcat")]]))
            return True
        if name in cats:
            await message.reply_text("❌ 该分类已存在", reply_markup=kb([[("⬅️ 返回", "a:pcat")]]))
            return True
        if len(cats) >= 12:
            await message.reply_text("❌ 最多 12 个分类，请先删除不用的", reply_markup=kb([[("⬅️ 返回", "a:pcat")]]))
            return True
        cats.append(name)
        db.update_settings(product_categories=cats)
        audit(uid, "添加商品分类", name)
        t, keyboard = page_admin_pcats()
        await message.reply_text(f"✅ 已添加分类「{h(name)}」\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 供需：添加分类 ----------
    if state == "sup_cat_add":
        clear_state(context)
        name = text.strip()
        s = db.get_settings()
        cats = list(s.get("supply_categories") or [])
        if not name or len(name) > 12:
            await message.reply_text("❌ 分类名需为 1~12 字", reply_markup=kb([[("⬅️ 返回", "a:sup:cats")]]))
            return True
        if name in cats:
            await message.reply_text("❌ 该分类已存在", reply_markup=kb([[("⬅️ 返回", "a:sup:cats")]]))
            return True
        if len(cats) >= 8:
            await message.reply_text("❌ 最多 8 个分类，请先删除不用的", reply_markup=kb([[("⬅️ 返回", "a:sup:cats")]]))
            return True
        cats.append(name)
        db.update_settings(supply_categories=cats)
        audit(uid, "添加供需分类", name)
        t, keyboard = page_admin_supply_cats()
        await message.reply_text(f"✅ 已添加分类「{h(name)}」\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True

    # ---------- 供需：设置频道 ----------
    if state == "sup_chid":
        clear_state(context)
        val = text.strip()
        if val in ("关闭", "clear", "off", "无"):
            db.update_settings(supply_channel_id="")
            audit(uid, "清空供需频道", "")
            t, keyboard = page_admin_supply()
            await message.reply_text("✅ 已清空供需频道配置（前台频道/双发选项已隐藏）\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
            return True
        if not (val.startswith("@") or val.startswith("-100")):
            await message.reply_text(
                "❌ 格式不对：请输入 @用户名 或 -100 开头的 chat_id，或发送「关闭」清空",
                reply_markup=kb([[("⬅️ 返回", "a:sup")]]),
            )
            return True
        db.update_settings(supply_channel_id=val)
        audit(uid, "设置供需频道", val)
        t, keyboard = page_admin_supply()
        await message.reply_text(
            f"✅ 供需频道已设置为 <code>{h(val)}</code>\n\n"
            "⚠️ 请确认机器人已在该频道且为管理员，否则频道供需发送失败会自动退款\n\n" + t,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
        return True

    # ---------- 供需：定价/防刷数值 ----------
    if state.startswith("sup_set:"):
        key = state.split(":", 1)[1]
        clear_state(context)
        try:
            ival = int(text)
        except ValueError:
            await message.reply_text("❌ 请输入整数", reply_markup=kb([[("⬅️ 返回", "a:sup:price")]]))
            return True
        minimum = 1 if key in ("supply_price_bot", "supply_price_channel", "supply_max_len") else 0
        if ival < minimum:
            await message.reply_text(f"❌ 不能小于 {minimum}", reply_markup=kb([[("⬅️ 返回", "a:sup:price")]]))
            return True
        db.update_settings(**{key: ival})
        audit(uid, "改供需配置", f"{key} = {ival}")
        t, keyboard = page_admin_supply_price()
        await message.reply_text("✅ 已更新\n\n" + t, reply_markup=keyboard, parse_mode="HTML")
        return True
    return False

async def _handle_broadcast_states(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, message: Any, text: str, photo_id: str, state: str) -> bool:
    """P2-3 split: branch group _handle_broadcast_states. True means the update was handled."""
    # ---------- 广播（接收内容 → 确认） ----------
    if state.startswith("bc:"):
        target = state[3:]
        ud(context)["state"] = f"bc_confirm:{target}"
        ud(context)["payload"] = {
            "target": target,
            "src": (message.chat_id, message.message_id),
        }
        tname = {"all": "全员", "with_points": "有积分用户", "no_points": "无积分用户"}.get(target, target)
        await message.reply_text(
            f"📣 <b>广播内容已收到</b>\n\n目标：{tname}\n\n确认发送？",
            parse_mode="HTML",
            reply_markup=kb([[("✅ 确认发送", "a:bcsend")], [("❌ 取消", "a:bc")]]),
        )
        return True

    if state.startswith("bc_confirm:"):
        await message.reply_text(
            "请点击上方「✅ 确认发送」或「❌ 取消」",
            reply_markup=kb([[("✅ 确认发送", "a:bcsend")], [("❌ 取消", "a:bc")]]),
        )
        return True
    return False


_STATE_HANDLERS = (
    _handle_user_states,
    _handle_grab_states,
    _handle_supply_states,
    _handle_product_states,
    _handle_admin_states,
    _handle_settings_states,
    _handle_broadcast_states,
)
