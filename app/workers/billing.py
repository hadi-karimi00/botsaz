"""Billing worker (arq): hourly charges, trial/monthly expiry, grace, reminders.

Runs every minute. Every money mutation goes through the wallet service with
an idempotency key (hourly charge key includes instance + hour bucket), so a
worker restart mid-hour never double-charges.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from aiogram import Bot
from arq import cron
from arq.connections import RedisSettings
from sqlalchemy import select

from app.bot.broadcast import campaign_tick
from app.bot.rich import deliver
from app.core.config import get_settings
from app.core.crypto import decrypt
from app.db.models import Instance, Plan
from app.db.session import SessionFactory
from app.provisioner.client import ProvisionerClient, ProvisionerError
from app.services import provisioning
from app.services import wallet as wallet_svc
from app.services.pricing import get_setting
from app.workers.scaling import resource_tick

S = get_settings()
provisioner = ProvisionerClient()


async def _notify(user_id: int, text: str) -> None:
    if not S.telegram_bot_token:
        return
    try:
        async with Bot(S.telegram_bot_token) as bot:
            await deliver(bot, user_id, text)
    except Exception as exc:
        print(f"[billing] notify failed for {user_id}: {type(exc).__name__}", flush=True)


async def _hourly(session, inst, now):
    plan = await session.get(Plan, inst.plan_id)
    price = Decimal(plan.hourly_price_toman)
    if inst.status == "suspended":
        balance = await wallet_svc.get_balance(session, inst.user_id)
        if balance < price * (plan.min_balance_hours or 48):
            return
        await provisioner.start(inst.domain)
        inst.status = "running"
        return "پس از شارژ دوباره روشن شد."
    if inst.status != "running":
        return
    paid_until = inst.meta.get("paid_until")
    if paid_until and datetime.fromisoformat(paid_until) > now:
        return
    bucket = int(now.timestamp()) // 3600
    try:
        tx = await wallet_svc.debit(session, inst.user_id, price, "hourly_charge",
                                    f"hourly:{inst.id}:{bucket}", ref=inst.domain, meta={"instance_id": inst.id})
    except wallet_svc.InsufficientFunds:
        await provisioner.stop(inst.domain)
        inst.status = "suspended"
        return "به علت تمام شدن موجودی متوقف شد. کیف پول را شارژ کن."
    inst.last_billed_at = tx.created_at
    inst.meta = {**inst.meta, "paid_until": (tx.created_at + timedelta(hours=1)).isoformat()}
    today = now.date().isoformat()
    if tx.balance_after < price * 24 and inst.meta.get("warned_on") != today:
        inst.meta["warned_on"] = today
        return "کمتر از ۲۴ ساعت موجودی دارد. کیف پول را شارژ کن."


async def _expiry(inst, now, grace_days):
    if not inst.expires_at:
        return
    remaining = inst.expires_at - now
    if remaining > timedelta(0):
        if inst.billing_mode == "monthly":
            for hours, label in [(1, "۱ ساعت"), (24, "۱ روز"), (72, "۳ روز"), (168, "۷ روز")]:
                if remaining <= timedelta(hours=hours):
                    key = f"reminded_{hours // 24 or '1h'}"
                    if not inst.meta.get(key):
                        inst.meta = {**inst.meta, key: True}
                        return f"تا {label} دیگر منقضی می‌شود. از مدیریت ربات تمدید کن."
                    break
        return
    if inst.status == "running":
        await provisioner.stop(inst.domain)
    if inst.is_trial:
        inst.status = "expired"
        return "به پایان دوره تست رسید. از مدیریت ربات پلن واقعی انتخاب کن."
    if inst.billing_mode != "monthly":
        return
    inst.status = "suspended"
    if not inst.meta.get("grace_until"):
        until = now + timedelta(days=grace_days)
        inst.meta = {**inst.meta, "grace_until": until.isoformat()}
        return f"منقضی شد. تا {grace_days} روز برای تمدید پیش از حذف فرصت داری."
    if now >= datetime.fromisoformat(inst.meta["grace_until"]):
        await provisioner.delete(inst.domain, inst.db_name, inst.db_user,
                                 decrypt(inst.db_password_encrypted), backup=True)
        inst.status = "deleted"
        return "پس از پایان مهلت تمدید حذف شد. بکاپ دیتابیس نگهداری شده است."


async def billing_tick(ctx) -> None:
    async with SessionFactory() as session:
        grace_days = int(await get_setting(session, "grace_days", "7"))
        ids = (await session.scalars(select(Instance.id).where(
            Instance.status.in_(("running", "stopped", "suspended")) |
            ((Instance.status == "provisioning") & (Instance.created_at < datetime.now(timezone.utc) - timedelta(minutes=10)))
        ))).all()
    for iid in ids:
        job = None
        try:
            async with SessionFactory() as session, session.begin():
                inst = await session.get(Instance, iid, with_for_update={"skip_locked": True})
                if not inst or inst.status not in ("running", "stopped", "suspended", "provisioning"):
                    continue
                now = datetime.now(timezone.utc)
                if inst.status == "provisioning":
                    if not inst.meta.get("job_id"):
                        continue
                    try:
                        job = await provisioner.get_job(inst.meta["job_id"])
                    except ProvisionerError as exc:
                        if exc.stage != "missing":
                            raise
                        if await provisioner.exists(inst.domain):
                            print(f"[billing] missing job for existing instance {iid}, review required", flush=True)
                            continue
                        job = {"status": "failed", "error": "installation job missing"}
                    result = await provisioning.settle(session, iid, job)
                    if result is None:
                        continue
                    notice = "فعال شد." if result.status == "running" else "نصب نشد. مبلغ کسرشده برگشت."
                elif inst.billing_mode == "hourly":
                    notice = await _hourly(session, inst, now)
                else:
                    notice = await _expiry(inst, now, grace_days)
            if job is not None:
                await provisioning.report_result(inst, job)
            if notice:
                await _notify(inst.user_id, f"ربات @{inst.bot_username or inst.domain} {notice}")
        except Exception as exc:
            print(f"[billing] instance {iid} tick failed: {type(exc).__name__}", flush=True)


class WorkerSettings:
    functions = [billing_tick]
    cron_jobs = [
        cron(resource_tick, minute=set(range(0, 60, 2)), second=25),
        cron(campaign_tick, second=set(range(0, 60, 10))),
        cron(billing_tick, minute=set(range(60)), second=0, run_at_startup=True),
    ]
    redis_settings = RedisSettings(
        host=S.redis_host, port=S.redis_port,
        password=S.redis_password or None, database=0,
    )
