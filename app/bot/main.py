"""Sales bot (aiogram) — full purchase flow (spec §6/§7):

/start -> terms gate (S1) -> main menu (colored) -> products -> plans ->
token (deleted on receipt, getMe-validated, duplicate-checked) -> admin id ->
summary -> atomic wallet debit (idempotent) -> provisioner job with live
progress edits -> success (running instance + referral commission) or
failure (auto-refund, S3). Manual top-ups with receipt + owner approval (S4).
Instance management: restart/stop/start/logs/delete-by-typing/convert (S8).
Billing lifecycle (hourly charge, expiry, grace) lives in app/workers.
"""
import asyncio
import json
import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import redis.asyncio as aioredis
import yaml
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, MenuButtonWebApp, Message, WebAppInfo
from sqlalchemy import func, select

from app.bot import admin, broadcast
from app.bot import keyboards as kb
from app.bot.rich import deliver
from app.core.config import get_settings
from app.core.crypto import decrypt, encrypt, fingerprint
from app.db.models import Instance, Payment, Plan, Product, Referral, Setting, Transaction, User
from app.db.session import SessionFactory
from app.provisioner.client import ProvisionerClient, ProvisionerError
from app.services import instances as inst_svc
from app.services import payments as pay_svc
from app.services import provisioning, readiness
from app.services import wallet as wallet_svc
from app.services.pricing import CATALOG, get_setting, list_plans

S = get_settings()
TEXTS = yaml.safe_load((Path(__file__).resolve().parent / "texts_fa.yaml").read_text(encoding="utf-8"))
BOT_USERNAME = ""
MINIAPP_URL = S.miniapp_url or f"https://{S.panel_domain}"
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,40}$")
STAGE_TEXT_KEYS = {
    "queued": "stage_queued", "creating_db": "stage_creating_db",
    "starting_container": "stage_starting_container",
    "checking_webapp": "stage_webapp", "setting_webhook": "stage_webhook",
    "waiting_health": "stage_waiting_health", "done": "stage_done",
}

redis_cli = aioredis.from_url(S.redis_url, decode_responses=True)
provisioner = ProvisionerClient()


# ── state (Redis, TTL) ────────────────────────────────────────────────────────

async def get_state(uid: int) -> dict | None:
    raw = await redis_cli.get(f"botstate:irt:{uid}")
    return json.loads(raw) if raw else None


async def set_state(uid: int, state: dict) -> None:
    await redis_cli.set(f"botstate:irt:{uid}", json.dumps(state), ex=900)


async def pop_state(uid: int, nonce: str, step: str = "confirm") -> dict | None:
    key = f"botstate:irt:{uid}"
    async with redis_cli.pipeline() as pipe:
        await pipe.watch(key)
        raw = await pipe.get(key)
        state = json.loads(raw) if raw else {}
        if state.get("step") != step or state["idempotency_key"].split(":")[-1] != nonce:
            return None
        pipe.multi()
        pipe.delete(key)
        try:
            await pipe.execute()
        except aioredis.WatchError:
            return None
        return state


async def clear_state(uid: int) -> None:
    await redis_cli.delete(f"botstate:irt:{uid}")


# ── users ─────────────────────────────────────────────────────────────────────

async def ensure_user(uid: int, username: str | None, ref_by: int | None = None) -> User:
    async with SessionFactory() as session, session.begin():
        user = (await session.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if user is None:
            valid_ref = None
            if ref_by and ref_by != uid:
                exists = (await session.execute(select(User.id).where(User.id == ref_by))).first()
                valid_ref = ref_by if exists else None
            user = User(id=uid, username=username, ref_by=valid_ref, balance_toman=Decimal("0"))
            session.add(user)
            if valid_ref:
                session.add(Referral(referrer_id=valid_ref, referred_id=uid))
            await session.flush()
        elif username and user.username != username:
            user.username = username
            await session.flush()
        return user


# ── rendering helpers ─────────────────────────────────────────────────────────

def fmt_money(d: Decimal) -> str:
    return f"{d:,.0f}"


def fmt_dt(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    from jdatetime import datetime as jalali

    return jalali.fromgregorian(datetime=dt.astimezone(ZoneInfo("Asia/Tehran"))).strftime("%Y/%m/%d %H:%M")


def status_label(status: str) -> str:
    return TEXTS.get(f"status_{status}", status)


async def safe_edit(message: Message, text: str, reply_markup=None) -> None:
    try:
        if message.photo or message.document:
            await message.edit_caption(caption=text[:1024], reply_markup=reply_markup)
        else:
            await deliver(message.bot, message.chat.id, text, reply_markup, message.message_id)
    except Exception as exc:
        print(f"[sales-bot] edit failed: {type(exc).__name__}", flush=True)


async def show_terms(message: Message) -> None:
    await safe_edit(message, TEXTS["terms_title"] + "\n\n" + TEXTS["terms_body"], kb.render_terms(TEXTS))


async def show_menu(message: Message, uid: int) -> None:
    await safe_edit(message, TEXTS["menu_title"], kb.render_main_menu(TEXTS, uid in S.owner_ids, S.channel_url, MINIAPP_URL))


async def answer(query: CallbackQuery, text: str | None = None, alert: bool = False) -> None:
    try:
        await query.answer(text, show_alert=alert)
    except Exception:
        pass


# ── telegram token validation ─────────────────────────────────────────────────

async def telegram_api(token: str, method: str) -> tuple[int, dict]:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(f"https://api.telegram.org/bot{token}/{method}")
            return resp.status_code, resp.json()
    except Exception:
        return 0, {}


# ── handlers ──────────────────────────────────────────────────────────────────

app = Dispatcher()


@app.message(CommandStart(), F.chat.type == "private")
async def on_start(message: Message, bot: Bot) -> None:
    user = message.from_user
    ref_by = None
    args = (message.text or "").split()
    if len(args) > 1 and args[1].isdecimal() and len(args[1]) <= 16:
        ref_by = int(args[1])
    await clear_state(user.id)
    me = await ensure_user(user.id, user.username, ref_by)
    if me.is_banned:
        return
    if me.terms_accepted_at is None:
        await deliver(bot, user.id, TEXTS["terms_title"] + "\n\n" + TEXTS["terms_body"], kb.render_terms(TEXTS))
    else:
        await deliver(bot, user.id, TEXTS["welcome_back"],
                      kb.render_main_menu(TEXTS, user.id in S.owner_ids, S.channel_url, MINIAPP_URL))
    if user.id in S.owner_ids:
        await owner_setup(bot, user.id)


async def setup_hidden(uid):
    async with SessionFactory() as session:
        return await get_setting(session, f"hide_setup:{uid}") == "1"


async def owner_setup(bot, uid, errors=None):
    if await setup_hidden(uid):
        if errors:
            await deliver(bot, uid, readiness.report(errors))
        return
    if errors is None:
        errors = await readiness.inspect()
    text = readiness.owner_report(BOT_USERNAME, MINIAPP_URL, errors)
    await deliver(bot, uid, text, kb.markup([
        [kb.btn_url("باز کردن BotFather", "https://t.me/BotFather")],
        [kb.btn_blue("دیگر نمایش نده", "admin:hide_setup")],
    ]))


async def _instance_label(session, inst: Instance) -> str:
    plan = (await session.execute(select(Plan).where(Plan.id == inst.plan_id))).scalar_one()
    plan_label = plan.kind if plan.kind != "monthly" else f"{plan.months} ماهه"
    if inst.is_trial:
        plan_label = TEXTS["trial_label"]
    return f"@{inst.bot_username or inst.domain} — {plan_label} — {status_label(inst.status)}"


async def _show_instance_detail(message: Message, uid: int, instance_id: int) -> None:
    async with SessionFactory() as session:
        inst = (await session.execute(select(Instance).where(Instance.id == instance_id))).scalar_one_or_none()
        if inst is None or inst.user_id != uid or inst.status == "deleted":
            await safe_edit(message, TEXTS["manage_empty"], kb.render_back_only(TEXTS, "menu:home"))
            return
        label = await _instance_label(session, inst)
    can_convert = inst.is_trial and inst.status in ("expired", "suspended")
    can_renew = inst.billing_mode == "monthly" and inst.status in ("running", "stopped", "suspended")
    text = TEXTS["instance_detail"].format(
        bot_username=inst.bot_username or inst.domain,
        status=status_label(inst.status),
        plan=label.split(" — ")[1] if " — " in label else inst.billing_mode,
        expires=fmt_dt(inst.expires_at),
    )
    buttons = kb.render_instance_detail(TEXTS, inst.id, inst.status, can_convert, can_renew)
    if inst.status == "running" and readiness.instance_guide(inst):
        buttons.inline_keyboard.insert(0, [kb.btn_blue("راهنمای فعال‌سازی مینی‌اپ", f"inst:guide:{inst.id}")])
    if launch := readiness.miniapp_launch(inst):
        buttons.inline_keyboard.insert(0, [kb.btn_url("باز کردن ربات", launch)])
    await safe_edit(message, text, buttons)


async def _run_provision(client: Bot, message: Message, inst_id: int, payload: dict) -> None:
    """Drive a provisioner job to completion, editing progress in place."""
    async def progress(text: str) -> None:
        await safe_edit(message, text)

    async def stage(name):
        await progress(TEXTS["install_starting"] + "\n" + TEXTS.get(STAGE_TEXT_KEYS.get(name, ""), name))

    inst = await provisioning.install(SessionFactory, provisioner, inst_id, payload, stage)
    if inst is None:
        await progress("وضعیت نصب هنوز مشخص نیست. از مدیریت ربات پیگیری کن.")
    elif inst.status == "failed":
        await progress(TEXTS["install_failed"])
    elif inst.status == "running":
        bot_username = inst.bot_username
        success_text = TEXTS["install_success"].format(bot_username=bot_username)
        rows = [[kb.btn_url(TEXTS["btn_open_bot"], f"https://t.me/{bot_username}")],
                [kb.btn_blue(TEXTS["btn_manage"], "menu:manage")]]
        if guide := readiness.instance_guide(inst):
            success_text += "\n" + TEXTS["install_success_miniapp"] + "\n\n" + guide
            rows.insert(1, [kb.btn_url("باز کردن BotFather", "https://t.me/BotFather")])
        await safe_edit(message, success_text, kb.markup(rows))


async def _my_bots(uid):
    async with SessionFactory() as session:
        mine = (await session.execute(
            select(Instance).where(Instance.user_id == uid, Instance.status != "deleted")
            .order_by(Instance.created_at.desc()).limit(20)
        )).scalars().all()
        items = []
        for inst in mine:
            items.append((inst.id, await _instance_label(session, inst)))
    return items


@app.message(Command("status", "restart"), F.chat.type == "private")
async def manage_command(message: Message, bot: Bot) -> None:
    uid = message.from_user.id
    me = await ensure_user(uid, message.from_user.username)
    if me.is_banned:
        return
    if not me.terms_accepted_at:
        await deliver(bot, uid, "ابتدا /start را بزن و قوانین را بپذیر.")
        return
    await clear_state(uid)
    items = await _my_bots(uid)
    name = "ری‌استارت" if message.text.startswith("/restart") else "بررسی وضعیت"
    prompt = f"ربات خودت را انتخاب کن و سپس «{name}» را بزن."
    await deliver(bot, uid, prompt if items else TEXTS["manage_empty"], kb.render_instance_list(TEXTS, items))


@app.callback_query()
async def on_callback(query: CallbackQuery, bot: Bot) -> None:
    client = bot
    data = query.data or ""
    uid = query.from_user.id
    msg = query.message
    try:
        me = await ensure_user(uid, query.from_user.username)
        if me.is_banned or not msg or msg.chat.id != uid:
            await answer(query)
            return
        if data in ("admin:hide_setup", "admin:show_setup"):
            admin.require_owner(uid)
            hide = data == "admin:hide_setup"
            async with SessionFactory.begin() as session:
                await session.merge(Setting(key=f"hide_setup:{uid}", value="1" if hide else "0"))
            await safe_edit(msg, "یادآوری مینی‌اپ خاموش شد." if hide else "یادآوری مینی‌اپ روشن شد.",
                            kb.render_back_only(TEXTS, "admin:stats"))
            await answer(query)
            return
        if me.terms_accepted_at is None and data != "terms:accept":
            await show_terms(msg)
            await answer(query)
            return

        if data == "terms:accept":
            async with SessionFactory() as session, session.begin():
                u = (await session.execute(select(User).where(User.id == uid))).scalar_one()
                u.terms_accepted_at = datetime.now(timezone.utc)
            await show_menu(msg, uid)

        elif data == "menu:home":
            await clear_state(uid)
            await show_menu(msg, uid)

        elif data == "menu:create":
            await clear_state(uid)
            async with SessionFactory() as session:
                products = (await session.execute(
                    select(Product).where(Product.is_active.is_(True)).order_by(Product.id)
                )).scalars().all()
                items = [(p.id, p.title_fa) for p in products]
            await safe_edit(msg, TEXTS["products_title"], kb.render_products(TEXTS, items))

        elif data.startswith("prod:view:"):
            await clear_state(uid)
            pid = int(data.split(":")[-1])
            async with SessionFactory() as session:
                product = (await session.execute(select(Product).where(Product.id == pid))).scalar_one()
                monthly = await list_plans(session, pid, "monthly")
                hourly = (await list_plans(session, pid, "hourly")) or [None]
                trial = (await list_plans(session, pid, "trial")) or [None]
            text = TEXTS["product_card"].format(
                title=product.title_fa, desc=product.desc_fa, version=CATALOG[product.slug][1],
                monthly_from=fmt_money(min(Decimal(p.price_toman) for p in monthly)) if monthly else "—",
                hourly_rate=fmt_money(Decimal(hourly[0].hourly_price_toman)) if hourly[0] else "—",
                trial_hours=f"{trial[0].trial_hours} ساعت (یک بار)" if trial[0] else "غیرفعال",
            )
            buttons = kb.render_product_card(TEXTS, pid, bool(trial[0]))
            if product.slug == "mirza":
                buttons.inline_keyboard.insert(-1, [kb.btn_url("منبع اصلی • ربات میرزا", "https://github.com/mahdiMGF2/mirzabot")])
            if product.slug == "pasargad":
                buttons.inline_keyboard.insert(-1, [kb.btn_url("منبع اصلی • پاسارگاد",
                    "https://github.com/alisystemit/Pasargad-Representatives-Bot-Telegram")])
            buttons.inline_keyboard.insert(-1, [kb.btn_url("مشخصات و منبع محصول",
                f"https://github.com/hadi-karimi00/botsaz/tree/main/products/{product.slug}")])
            await safe_edit(msg, text, buttons)

        elif data.startswith("trial:start:"):
            pid = int(data.split(":")[-1])
            async with SessionFactory() as session:
                trial_plans = await list_plans(session, pid, "trial")
            if not trial_plans:
                await answer(query, TEXTS["generic_error"], alert=True)
                return
            async with SessionFactory() as session:
                already = (await session.execute(
                    select(Instance.id).where(Instance.user_id == uid, Instance.status != "failed",
                                              Instance.is_trial.is_(True) | Instance.meta["used_trial"].as_boolean())
                )).first()
            if already:
                await answer(query, "تست رایگان قبلاً برای حسابت استفاده شده است.", alert=True)
                return
            await set_state(uid, {"step": "await_token", "product_id": pid, "plan_id": trial_plans[0].id, "mode": "buy"})
            await safe_edit(msg, TEXTS["ask_token"], kb.render_back_only(TEXTS))

        elif data.startswith("plan:choose:") or data == "plan:choose":
            pid = int(data.split(":")[-1]) if data != "plan:choose" else 1
            st = await get_state(uid)
            back = "menu:manage" if (st and st.get("mode") == "convert") else f"prod:view:{pid}"
            if st:
                st["product_id"] = pid
                await set_state(uid, st)
            await safe_edit(msg, TEXTS["plan_choose_title"], kb.render_plan_choose(TEXTS, pid, back, bool(st and st.get("renew"))))

        elif data.startswith("plan:monthly:"):
            pid = int(data.split(":")[-1])
            async with SessionFactory() as session:
                plans = await list_plans(session, pid, "monthly")
            items = [(p.id, p.months, fmt_money(Decimal(p.price_toman))) for p in plans]
            await safe_edit(msg, TEXTS["monthly_title"], kb.render_monthly_plans(TEXTS, items, pid))

        elif data.startswith("plan:pick:"):
            plan_id = int(data.split(":")[-1])
            st = await get_state(uid) or {}
            if st.get("mode") == "convert":
                st.update({"step": "confirm", "plan_id": plan_id,
                           "idempotency_key": f"convert:{st['instance_id']}:{secrets.token_hex(8)}"})
                async with SessionFactory() as session:
                    plan = (await session.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
                    product = (await session.execute(select(Product).where(Product.id == plan.product_id))).scalar_one()
                    inst = await inst_svc.owned(session, int(st["instance_id"]), uid)
                st["quote"] = str(inst_svc.display_price(plan))
                await set_state(uid, st)
                text = TEXTS["summary_body"].format(
                    product=product.title_fa,
                    plan=f"{plan.months} ماهه",
                    price=fmt_money(inst_svc.display_price(plan)),
                    bot_username=inst.bot_username, admin_id=inst.admin_telegram_id, webhook_warn="")
                await safe_edit(msg, text, kb.render_confirm(TEXTS, st["idempotency_key"].split(":")[-1]))
            else:
                st.update({"step": "await_token", "plan_id": plan_id, "mode": st.get("mode", "buy")})
                if "product_id" not in st:
                    async with SessionFactory() as session:
                        plan = (await session.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
                        st["product_id"] = plan.product_id
                await set_state(uid, st)
                await safe_edit(msg, TEXTS["ask_token"], kb.render_back_only(TEXTS))

        elif data.startswith("plan:hourly:") and data != "plan:hourly:go":
            pid = int(data.split(":")[-1])
            async with SessionFactory() as session:
                hourly = (await list_plans(session, pid, "hourly")) or []
            if not hourly:
                await answer(query, TEXTS["generic_error"], alert=True)
                return
            plan = hourly[0]
            st = await get_state(uid) or {}
            st.update({"step": "await_token", "plan_id": plan.id, "mode": st.get("mode", "buy"), "product_id": pid})
            await set_state(uid, st)
            rate = Decimal(plan.hourly_price_toman)
            text = TEXTS["hourly_body"].format(rate=fmt_money(rate), min_hours=plan.min_balance_hours,
                                                min_amount=fmt_money(rate * plan.min_balance_hours))
            await safe_edit(msg, text, kb.markup([[kb.btn_green(TEXTS["btn_continue"], "plan:hourly:go")],
                                                   [kb.btn_red(TEXTS["btn_back"], f"plan:choose:{pid}")]]))

        elif data == "plan:hourly:go":
            st = await get_state(uid)
            if st and st.get("mode") == "convert" and st.get("instance_id"):
                st.update({"step": "confirm",
                           "idempotency_key": f"convert:{st['instance_id']}:{secrets.token_hex(8)}"})
                async with SessionFactory() as session:
                    plan = (await session.execute(select(Plan).where(Plan.id == int(st["plan_id"])))) .scalar_one()
                    product = (await session.execute(select(Product).where(Product.id == plan.product_id))).scalar_one()
                    inst = await inst_svc.owned(session, int(st["instance_id"]), uid)
                st["quote"] = str(inst_svc.display_price(plan))
                await set_state(uid, st)
                text = TEXTS["summary_body"].format(
                    product=product.title_fa, plan=TEXTS["btn_plan_hourly"] + " • نرخ هر ساعت",
                    price=fmt_money(inst_svc.display_price(plan)),
                    bot_username=inst.bot_username, admin_id=inst.admin_telegram_id, webhook_warn="")
                await safe_edit(msg, text, kb.render_confirm(TEXTS, st["idempotency_key"].split(":")[-1]))
            elif st and st.get("step") == "await_token":
                await safe_edit(msg, TEXTS["ask_token"], kb.render_back_only(TEXTS))
            else:
                await answer(query, TEXTS["generic_error"], alert=True)
                return

        elif data.startswith("buy:confirm:"):
            st = await pop_state(uid, data.split(":")[-1])  # consumed once: double-clicks cannot double-charge
            if not st or st.get("step") != "confirm":
                await answer(query, TEXTS["order_already"], alert=True)
                return
            await safe_edit(msg, TEXTS["install_starting"], None)
            asyncio.create_task(_confirm_and_provision(client, msg, uid, st))

        elif data == "menu:manage":
            await clear_state(uid)
            items = await _my_bots(uid)
            if not items:
                await safe_edit(msg, TEXTS["manage_empty"], kb.render_back_only(TEXTS))
            else:
                await safe_edit(msg, TEXTS["manage_title"], kb.render_instance_list(TEXTS, items))

        elif data.startswith("inst:guide:"):
            async with SessionFactory() as session:
                inst = await inst_svc.owned(session, int(data.split(":")[-1]), uid)
            guide = readiness.instance_guide(inst)
            if not guide or inst.status != "running":
                raise inst_svc.InvalidOrder("مینی‌اپ این ربات در دسترس نیست.")
            await safe_edit(msg, guide, kb.markup([
                [kb.btn_url("باز کردن BotFather", "https://t.me/BotFather")],
                [kb.btn_red(TEXTS["btn_back"], f"inst:view:{inst.id}")]]))

        elif data.startswith("inst:view:"):
            await clear_state(uid)
            await _show_instance_detail(msg, uid, int(data.split(":")[-1]))

        elif data.startswith("inst:convert:"):
            inst_id = int(data.split(":")[-1])
            async with SessionFactory() as session:
                inst = await inst_svc.owned(session, inst_id, uid)
            await set_state(uid, {"step": "convert_choose", "mode": "convert", "instance_id": inst_id,
                                  "product_id": inst.product_id, "renew": inst.billing_mode == "monthly"})
            await safe_edit(msg, TEXTS["plan_choose_title"],
                            kb.render_plan_choose(TEXTS, inst.product_id, f"inst:view:{inst_id}", inst.billing_mode == "monthly"))

        elif data.startswith("inst:"):
            action, inst_id = data.split(":")[1], int(data.split(":")[-1])
            async with SessionFactory() as session:
                inst = await inst_svc.owned(session, inst_id, uid)
            if action == "status":
                try:
                    current = await inst_svc.runtime_status(inst, provisioner)
                except ProvisionerError:
                    current = "دریافت وضعیت ممکن نشد. دوباره تلاش کن."
                await safe_edit(msg, f"@{inst.bot_username}\nوضعیت اجرا: {current}\nوضعیت اشتراک: {status_label(inst.status)}",
                                kb.markup([[kb.btn_blue("بررسی دوباره", data)],
                                           [kb.btn_red(TEXTS["btn_back"], f"inst:view:{inst_id}")]]))
            elif action == "logs":
                try:
                    logs = await provisioner.logs(inst.domain, tail=60)
                except ProvisionerError as exc:
                    await answer(query, str(exc)[:180], alert=True)
                    return
                logs = logs.replace(decrypt(inst.bot_token_encrypted), "***").replace(decrypt(inst.db_password_encrypted), "***")[-3000:]
                await safe_edit(msg, TEXTS["logs_title"].format(bot_username=inst.bot_username or inst.domain) + "\n" + logs,
                                kb.render_back_only(TEXTS, f"inst:view:{inst_id}"))
            elif action == "delete":
                await set_state(uid, {"step": "await_delete_text", "instance_id": inst_id})
                await safe_edit(msg, TEXTS["delete_prompt"].format(bot_username=inst.bot_username or inst.domain),
                                kb.render_back_only(TEXTS, f"inst:view:{inst_id}"))
            elif action in ("stop", "start", "restart"):
                try:
                    async with SessionFactory() as session, session.begin():
                        await inst_svc.manage(session, provisioner, inst_id, uid, action)
                except ProvisionerError as exc:
                    await answer(query, str(exc)[:180], alert=True)
                    return
                await _show_instance_detail(msg, uid, inst_id)
            else:
                await _show_instance_detail(msg, uid, inst_id)

        elif data == "menu:account":
            await clear_state(uid)
            async with SessionFactory() as session:
                bal = await wallet_svc.get_balance(session, uid)
            text = TEXTS["account_body"].format(uid=uid, balance=fmt_money(bal))
            await safe_edit(msg, text, kb.markup([[kb.btn_green(TEXTS["btn_topup"], "account:topup")],
                                                   [kb.btn_red(TEXTS["btn_back"], "menu:home")]]))

        elif data == "account:topup":
            await safe_edit(msg, TEXTS["topup_title"], kb.render_topup_presets(TEXTS, [str(x) for x in await topup_prices()]))

        elif data.startswith("topup:amt:"):
            amount = Decimal(data.split(":")[-1])
            await _start_topup(client, msg, uid, amount)

        elif data == "topup:custom":
            await set_state(uid, {"step": "await_amount"})
            await safe_edit(msg, TEXTS["ask_amount"], kb.render_back_only(TEXTS, "menu:account"))

        elif data == "menu:referral":
            async with SessionFactory() as session:
                joined = (await session.execute(select(func.count()).select_from(Referral).where(Referral.referrer_id == uid))).scalar()
                purchases = (await session.execute(select(func.count()).select_from(Instance).where(
                    Instance.user_id.in_(select(Referral.referred_id).where(Referral.referrer_id == uid)),
                    Instance.is_trial.is_(False), Instance.status != "failed"))).scalar()
                from app.db.models import Transaction as Tx

                comm = (await session.execute(select(func.coalesce(func.sum(Tx.amount_toman), 0)).where(
                    Tx.user_id == uid, Tx.type == "referral_commission"))).scalar()
            text = TEXTS["referral_body"].format(
                link=f"https://t.me/{BOT_USERNAME}?start={uid}" if BOT_USERNAME else str(uid),
                joined=joined, purchases=purchases, commission=fmt_money(Decimal(comm)))
            await safe_edit(msg, text, kb.render_back_only(TEXTS))

        elif data == "menu:support":
            async with SessionFactory() as session:
                support = await get_setting(session, "support_username", S.support_username)
            await safe_edit(msg, TEXTS["support_body"].format(support=support), kb.render_back_only(TEXTS))

        elif data == "menu:miniapp":
            await answer(query, TEXTS["miniapp_soon"], alert=True)
            return

        elif data == "prod:demo":
            await answer(query, TEXTS["demo_soon"], alert=True)
            return

        elif data.startswith("bc:"):
            async with SessionFactory.begin() as session:
                text, buttons, state = await broadcast.view(session, uid, data)
            if state:
                await set_state(uid, state)
            else:
                await clear_state(uid)
            await safe_edit(msg, text, buttons)

        elif data in ("admin:health", "admin:webapp"):
            admin.require_owner(uid)
            await answer(query)
            await clear_state(uid)
            errors = await readiness.inspect()
            rows = [[kb.btn_blue("بررسی دوباره", data)], [kb.btn_red(TEXTS["btn_back"], "admin:stats")]]
            text = readiness.report(errors)
            if data == "admin:webapp" and "https" not in errors:
                text = readiness.guide(BOT_USERNAME, MINIAPP_URL)
                rows.insert(0, [kb.btn_url("باز کردن BotFather", "https://t.me/BotFather")])
            hidden = await setup_hidden(uid)
            rows.insert(-1, [kb.btn_blue("فعال کردن یادآوری" if hidden else "دیگر نمایش نده",
                                         "admin:show_setup" if hidden else "admin:hide_setup")])
            await safe_edit(msg, text, kb.markup(rows))
            return

        elif data == "admin:stats" and uid in S.owner_ids:
            await clear_state(uid)
            async with SessionFactory() as session:
                users = (await session.execute(select(func.count()).select_from(User))).scalar()
                running = (await session.execute(select(func.count()).select_from(Instance).where(Instance.status == "running"))).scalar()
                pending = (await session.execute(select(func.count()).select_from(Payment).where(Payment.status == "awaiting_approval"))).scalar()
                blocked = await session.scalar(select(func.count(User.id)).where(User.is_banned.is_(True)))
                credit = await session.scalar(select(func.sum(User.balance_toman)))
                deposits = await session.scalar(select(func.sum(Payment.amount_toman)).where(Payment.status == "confirmed"))
                sales = await session.scalar(select(func.sum(Transaction.amount_toman)).where(
                    Transaction.type.in_(["purchase","renewal","hourly_charge","refund"])))
            text = TEXTS["admin_body"].format(users=users, running=running, pending=pending)
            text += (f"\nکاربران مسدود: {blocked}\nاعتبار کاربران: {fmt_money(credit or 0)} تومان"
                     f"\nشارژ تأییدشده: {fmt_money(deposits or 0)} تومان"
                     f"\nفروش پس از بازپرداخت: {fmt_money(-(sales or 0))} تومان")
            await safe_edit(msg, text, kb.render_admin(TEXTS))

        elif data.startswith("admin:apply:"):
            admin.require_owner(uid)
            st = await pop_state(uid, data.split(":")[-1], "admin_confirm")
            if not st:
                await answer(query, "این درخواست منقضی یا اجرا شده است.", alert=True)
                return
            await answer(query, "در حال انجام عملیات…")
            try:
                async with SessionFactory.begin() as session:
                    notice = await admin.apply(session, provisioner, uid, st)
                if notice:
                    await readiness.notify(notice)
                result = f"انجام شد • {admin.LABEL[st['action']]}"
            except wallet_svc.InsufficientFunds:
                result = "موجودی کاربر کافی نیست."
            except inst_svc.InvalidOrder as exc:
                result = str(exc)
            except ProvisionerError as exc:
                result = str(exc) if st["action"] == "delete" else "سرویس مدیریت پاسخ موفق نداد. وضعیت ربات را بررسی کن."
                if st["action"] == "scale":
                    result = "ارتقا تأیید نشد. منابع را دوباره بررسی کن. اگر سرور تغییر زنده را پشتیبانی نمی‌کند، ربات را در زمان مناسب خاموش کن و دوباره ارتقا بده."
            back = f"admin:bot:{st['target']}" if st["action"] in ("scale", "autoon", "autooff") else "admin:stats"
            await safe_edit(msg, result, kb.render_back_only(TEXTS, back))
            return

        elif data.startswith("admin:"):
            async with SessionFactory() as session:
                text, buttons, state = await admin.view(session, uid, data)
            if state:
                await set_state(uid, state)
            else:
                await clear_state(uid)
            await safe_edit(msg, text, buttons)

        elif data.startswith("payment:view:") and uid in S.owner_ids:
            pid = int(data.split(":")[-1])
            async with SessionFactory() as session:
                p = (await session.execute(select(Payment).where(Payment.id == pid))).scalar_one()
            text = TEXTS["admin_payment_notice"].format(payment_id=p.id, uid=p.user_id, amount=fmt_money(Decimal(p.amount_toman)))
            await safe_edit(msg, text, kb.render_payment_admin(TEXTS, pid))

        elif data.startswith(("payment:approve:", "payment:reject:")) and uid in S.owner_ids:
            action, pid = data.split(":")[1], int(data.split(":")[-1])
            try:
                async with SessionFactory() as session, session.begin():
                    if action == "approve":
                        payment = await pay_svc.approve_manual(session, pid, uid)
                        done_text = TEXTS["payment_done_approved"]
                        user_notice = TEXTS["payment_approved_user"].format(
                            payment_id=pid, amount=fmt_money(Decimal(payment.amount_toman)))
                    else:
                        payment = await pay_svc.reject_manual(session, pid, uid)
                        done_text = TEXTS["payment_done_rejected"]
                        user_notice = TEXTS["payment_rejected_user"].format(payment_id=pid)
            except pay_svc.InvalidPaymentState:
                await answer(query, TEXTS["generic_error"], alert=True)
                return
            await safe_edit(msg, done_text, kb.render_back_only(TEXTS, "admin:stats"))
            try:
                await deliver(client, payment.user_id, user_notice)
            except Exception:
                pass

        else:
            await show_menu(msg, uid)

        await answer(query)
    except inst_svc.InvalidOrder as exc:
        await answer(query, str(exc), alert=True)
    except Exception as exc:
        print(f"[sales-bot] callback failed: {type(exc).__name__}", flush=True)
        await answer(query, TEXTS["generic_error"], alert=True)


async def topup_prices():
    async with SessionFactory() as session:
        base = int(await get_setting(session, "preset", "199000"))
    return [base * n for n in (1, 2, 3, 5)]


async def _start_topup(client: Bot, message: Message, uid: int, amount: Decimal) -> None:
    async with SessionFactory() as session, session.begin():
        lo = Decimal(await get_setting(session, "topup_min_toman", "10000"))
        hi = Decimal(await get_setting(session, "topup_max_toman", "50000000"))
        if not amount.is_finite() or amount < lo or amount > hi or amount != amount.quantize(Decimal("1")):
            await answer_text(client, message, TEXTS["amount_invalid"].format(min=lo, max=hi))
            return
        payment = await pay_svc.create_manual_topup(session, uid, amount)
        pid = payment.id
        card = await get_setting(session, "manual_card_number", S.manual_card_number) or "—"
    await set_state(uid, {"step": "await_receipt", "payment_id": pid})
    text = TEXTS["manual_instructions"].format(amount=fmt_money(amount), card=card, payment_id=pid)
    buttons = kb.render_back_only(TEXTS, "menu:account")
    if message.from_user and message.from_user.id == uid:
        await deliver(client, uid, text, buttons)
    else:
        await safe_edit(message, text, buttons)


async def answer_text(client: Bot, message: Message, text: str) -> None:
    try:
        await deliver(client, message.chat.id, text)
    except Exception:
        pass


async def _confirm_and_provision(client: Bot, message: Message, uid: int, st: dict) -> None:
    """Runs after buy:confirm (state already popped, so this runs exactly once)."""
    chat_id, mid = message.chat.id, message.message_id
    try:
        if st.get("mode") == "convert":
            await _do_convert(client, chat_id, mid, uid, st)
            return
        if not await readiness.can_sell():
            await _edit_safe(client, chat_id, mid, TEXTS["temporarily_unavailable"])
            return
        plan_id = int(st["plan_id"])
        bot_token = decrypt(st["token_encrypted"])
        async with SessionFactory() as session, session.begin():
            plan = (await session.execute(select(Plan).where(Plan.id == plan_id))).scalar_one()
            product = (await session.execute(select(Product).where(Product.id == st["product_id"]))).scalar_one()
            if Decimal(st["quote"]) != inst_svc.display_price(plan):
                raise inst_svc.InvalidOrder("قیمت پلن تغییر کرده است. دوباره انتخاب کن.")
            inst = await inst_svc.create_purchase(
                session, user_id=uid, product_id=product.id, plan=plan,
                bot_token=bot_token, bot_username=st.get("bot_username"),
                admin_telegram_id=int(st["admin_telegram_id"]),
                idempotency_key=st["idempotency_key"],
            )
            payload = provisioning.payload(inst, plan)
            inst_id = inst.id
        await _run_provision(client, message, inst_id, payload)
    except inst_svc.InvalidOrder as exc:
        await _edit_safe(client, chat_id, mid, str(exc))
    except ProvisionerError:
        await _edit_safe(client, chat_id, mid, TEXTS["generic_error"])
    except inst_svc.DuplicateToken:
        await _edit_safe(client, chat_id, mid, TEXTS["token_duplicate"])
    except wallet_svc.InsufficientFunds:
        await _edit_safe(client, chat_id, mid, "موجودی کافی نیست. ابتدا کیف پول را شارژ کن.")
    except Exception as exc:
        print(f"[sales-bot] confirm failed: {type(exc).__name__}", flush=True)
        await readiness.notify(f"⚠️ خطای ثبت سفارش\nشناسه کاربر: {uid}\nگزارش sales-bot و تراکنش‌ها را بررسی کن.")
        await _edit_safe(client, chat_id, mid, TEXTS["generic_error"])


async def _edit_safe(client: Bot, chat_id: int, mid: int, text: str) -> None:
    try:
        await deliver(client, chat_id, text, message_id=mid)
    except Exception:
        pass


async def _do_convert(client: Bot, chat_id: int, mid: int, uid: int, st: dict) -> None:
    async with SessionFactory() as session, session.begin():
        inst = await inst_svc.change_plan(session, provisioner, int(st["instance_id"]), uid,
                                          int(st["plan_id"]), st["idempotency_key"], st["quote"])
    await _edit_safe(client, chat_id, mid, f"پلن ربات @{inst.bot_username} با موفقیت به‌روز شد.")


@app.message(F.chat.type == "private")
async def on_private_text(message: Message, bot: Bot) -> None:
    client = bot
    uid = message.from_user.id
    st = await get_state(uid)
    if not st:
        return
    user = await ensure_user(uid, message.from_user.username)
    if user.is_banned or not user.terms_accepted_at:
        await clear_state(uid)
        return
    step = st.get("step")

    if step == "campaign" and uid in S.owner_ids:
        if message.media_group_id or not (message.text or message.photo or message.video or message.document or message.voice):
            await deliver(client, uid, "یک پیام یا فایل تکی بفرست. آلبوم پشتیبانی نمی‌شود.")
            return
        await clear_state(uid)
        text, buttons, _ = await broadcast.preview(client, message, uid, st)
        await deliver(client, uid, text, buttons)
        return

    if step == "admin_input" and message.text:
        try:
            async with SessionFactory() as session:
                text, buttons, state = await admin.read_input(session, uid, st, message.text)
        except inst_svc.InvalidOrder as exc:
            await deliver(client, uid, str(exc))
            return
        if state:
            await set_state(uid, state)
        else:
            await clear_state(uid)
        await deliver(client, uid, text, buttons)
        return

    if step == "await_token" and message.text:
        token = message.text.strip()
        try:
            await message.delete()  # token message disappears immediately (S2)
        except Exception:
            pass
        if token == S.telegram_bot_token or not TOKEN_RE.match(token):
            await deliver(client, uid, TEXTS["token_invalid"])
            return
        code, me = await telegram_api(token, "getMe")
        if code != 200 or not me.get("ok") or not (me.get("result") or {}).get("username"):
            await deliver(client, uid, TEXTS["token_invalid"])
            return
        fp = fingerprint(token)
        async with SessionFactory() as session:
            dup = (await session.execute(
                select(Instance.id).where(Instance.bot_token_fingerprint == fp, Instance.status.not_in(("deleted", "failed")))
            )).first()
        if dup:
            await deliver(client, uid, TEXTS["token_duplicate"])
            return
        _, wh = await telegram_api(token, "getWebhookInfo")
        st.update({"step": "await_admin_id", "token_encrypted": encrypt(token),
                   "bot_username": me["result"]["username"],
                   "webhook_warn": bool((wh.get("result") or {}).get("url"))})
        await set_state(uid, st)
        await deliver(client, uid, TEXTS["ask_admin_id"])
        return

    if step == "await_admin_id" and message.text:
        raw = message.text.strip()
        if not raw.isdecimal() or len(raw) > 16 or not 0 < int(raw) < 2**52:
            await deliver(client, uid, TEXTS["admin_id_invalid"])
            return
        st.update({"step": "confirm", "admin_telegram_id": int(raw),
                   "idempotency_key": f"buy:{uid}:{secrets.token_hex(8)}"})
        async with SessionFactory() as session:
            plan = (await session.execute(select(Plan).where(Plan.id == int(st["plan_id"])))) .scalar_one()
            product = (await session.execute(select(Product).where(Product.id == int(st["product_id"])))) .scalar_one()
        price = inst_svc.display_price(plan)
        st["quote"] = str(price)
        await set_state(uid, st)
        plan_label = (f"{plan.months} ماهه" if plan.kind == "monthly"
                      else TEXTS["trial_label"] if plan.kind == "trial" else TEXTS["btn_plan_hourly"] + " • نرخ هر ساعت")
        warn = TEXTS["webhook_warn"] if st.get("webhook_warn") and S.instance_mode == "polling" else ""
        text = TEXTS["summary_body"].format(
            product=product.title_fa, plan=plan_label, price=fmt_money(price),
            bot_username=st["bot_username"], admin_id=raw, webhook_warn=warn)
        await deliver(client, uid, text, kb.render_confirm(TEXTS, st["idempotency_key"].split(":")[-1]))
        return

    if step == "await_amount" and message.text:
        try:
            amount = Decimal(message.text.strip())
        except InvalidOperation:
            await deliver(client, uid, TEXTS["amount_invalid"].format(min="10000", max="50000000"))
            return
        await _start_topup(client, message, uid, amount)
        return

    if step == "await_receipt":
        file_id = None
        if message.photo:
            file_id = message.photo[-1].file_id
        elif message.document and (message.document.mime_type or "").startswith("image/"):
            file_id = message.document.file_id
        if not file_id:
            await deliver(client, uid, TEXTS["receipt_wait_photo"])
            return
        pid = int(st["payment_id"])
        async with SessionFactory() as session, session.begin():
            try:
                payment = await pay_svc.mark_awaiting_approval(session, pid, file_id, uid)
            except pay_svc.InvalidPaymentState:
                await clear_state(uid)
                await deliver(client, uid, TEXTS["generic_error"])
                return
            amount = payment.amount_toman
        await clear_state(uid)
        await deliver(client, uid, TEXTS["receipt_received"])
        notice = TEXTS["admin_payment_notice"].format(payment_id=pid, uid=uid, amount=fmt_money(Decimal(amount)))
        for oid in S.owner_ids:
            try:
                await deliver(client, oid, notice, kb.render_payment_admin(TEXTS, pid),
                              media=("photo" if message.photo else "document", file_id))
            except Exception as exc:
                print(f"[sales-bot] receipt delivery failed: {type(exc).__name__}", flush=True)
                await deliver(client, oid, notice, kb.render_payment_admin(TEXTS, pid))
        return

    if step == "await_delete_text" and message.text:
        inst_id = int(st["instance_id"])
        try:
            async with SessionFactory() as session, session.begin():
                await inst_svc.manage(session, provisioner, inst_id, uid, "delete", message.text)
        except inst_svc.InvalidOrder:
            await deliver(client, uid, TEXTS["delete_wrong"], kb.render_back_only(TEXTS, "menu:manage"))
            return
        except ProvisionerError as exc:
            await deliver(client, uid, str(exc), kb.render_back_only(TEXTS, "menu:manage"))
            await readiness.notify(f"⚠️ حذف سفارش #{inst_id} کامل نشد\n"
                                   + ("فضای بکاپ و اتصال MariaDB را بررسی کن." if exc.stage == "backup"
                                      else "وضعیت کانتینر و سرویس نصب را بررسی کن."))
            return
        await clear_state(uid)
        await deliver(client, uid, TEXTS["delete_done"], kb.render_back_only(TEXTS, "menu:manage"))
        return


async def main() -> None:
    global BOT_USERNAME
    ready = Path("/tmp/seller-ready")
    ready.unlink(missing_ok=True)
    if not S.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is empty — set it in .env")
    if not S.owner_ids:
        raise SystemExit("Set TELEGRAM_OWNER_IDS before starting the sales bot")
    async with Bot(S.telegram_bot_token) as bot:
        try:
            me = await bot.get_me()
            hook = await bot.get_webhook_info()
        except Exception as exc:
            await readiness.notify(readiness.report(["telegram"]))
            raise SystemExit(f"Telegram startup failed: {type(exc).__name__}") from None
        BOT_USERNAME = me.username or ""
        if hook.url:
            await readiness.notify(readiness.report(["webhook"]))
            raise SystemExit("Existing seller webhook detected")
        # Give the API and HTTPS router time to become ready on first boot.
        errors = await readiness.inspect()
        if errors:
            await asyncio.sleep(5)
            errors = await readiness.inspect()
        if "https" not in errors and S.instance_mode == "webhook":
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="فروشگاه", web_app=WebAppInfo(url=MINIAPP_URL))
                )
            except Exception:
                errors.append("menu")
        for owner in S.owner_ids:
            try:
                await owner_setup(bot, owner, errors)
            except Exception:
                await readiness.notify(readiness.report(errors), recipient=owner)
        if "redis" in errors or "postgres" in errors:
            raise SystemExit("Database or Redis unavailable")
        print(f"[sales-bot] starting @{BOT_USERNAME} mode={S.instance_mode}", flush=True)
        try:
            ready.touch()
            await app.start_polling(bot, close_bot_session=False, allowed_updates=["message", "callback_query"])
        finally:
            ready.unlink(missing_ok=True)
            await redis_cli.aclose()


if __name__ == "__main__":
    asyncio.run(main())
