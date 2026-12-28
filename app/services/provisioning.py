"""One install flow for chat and Mini App. The billing worker reconciles delayed results."""

import asyncio
import logging

from app.core.config import get_settings
from app.core.crypto import decrypt
from app.provisioner.client import ProvisionerError
from app.services import readiness
from app.services.instances import finalize_failure, finalize_success

log = logging.getLogger(__name__)


def payload(inst, plan):
    settings = get_settings()
    inst.meta = {**inst.meta, "delivery_mode": settings.instance_mode}
    if settings.instance_mode != "polling":
        inst.meta = {**inst.meta, "miniapp_url": f"https://{settings.panel_domain}/{inst.domain}/app/"}
    return {
        "job_id": inst.meta["job_id"],
        "slug": inst.domain,
        "image": inst.meta.get("image", settings.product_image),
        "delivery_mode": settings.instance_mode,
        "domain": settings.panel_domain if settings.instance_mode != "polling" else None,
        "bot_username": inst.bot_username,
        "bot_token": decrypt(inst.bot_token_encrypted),
        "admin_telegram_id": inst.admin_telegram_id,
        "db_name": inst.db_name,
        "db_user": inst.db_user,
        "db_password": decrypt(inst.db_password_encrypted),
        "max_connections": 20,
        "limits": {"cpu": float(plan.cpu_limit), "mem_mb": plan.mem_limit_mb, "pids": plan.pids_limit},
    }


async def settle(session, iid, job):
    if job["status"] == "done":
        return await finalize_success(session, iid, job["container_id"])
    if job["status"] == "failed":
        return await finalize_failure(session, iid, job.get("error") or "installation failed")


def telegram_tip(error):
    # Never relay arbitrary service messages, URLs, credentials or response bodies.
    parts = str(error).split()
    if len(parts) != 3 or parts[0] != "Telegram" or parts[1] not in {
        "setWebhook", "getWebhookInfo", "setChatMenuButton", "getChatMenuButton"
    }:
        return "ارتباط سرویس نصب با تلگرام را بررسی کن."
    method, reason = parts[1:]
    tips = {
        "dns": "تلگرام نتوانست آدرس دامنه را به IP عمومی معتبر تبدیل کند. رکوردهای A و AAAA را بررسی کن.",
        "bad_webhook": "تلگرام آدرس وب‌هوک را نپذیرفت. دامنه و پورت HTTPS را بررسی کن.",
        "http_400": "تلگرام درخواست را نپذیرفت (۴۰۰). آدرس و تنظیمات ربات را بررسی کن.",
        "http_401": "توکن ربات محصول توسط تلگرام رد شد (۴۰۱).",
        "http_403": "تلگرام دسترسی ربات محصول را رد کرد (۴۰۳).",
        "http_429": "محدودیت موقت تلگرام (۴۲۹). کمی بعد دوباره تلاش کن.",
        "network": "اتصال سرویس نصب به api.telegram.org برقرار نشد. DNS و دسترسی خروجی سرور را بررسی کن.",
        "timeout": "پاسخ تلگرام در مهلت مقرر دریافت نشد.",
        "mismatch": "آدرس ثبت‌شده با آدرس سفارش متفاوت است. اجرای هم‌زمان همین ربات را بررسی کن.",
        "invalid_response": "پاسخ سرویس تلگرام قابل خواندن نبود.",
    }
    return f"مرحله: {method}\n" + tips.get(reason, "پاسخ موفق از تلگرام دریافت نشد.")


async def report_result(inst, job, *, chat=False):
    if inst.status == "failed":
        tip = {
            "creating_db": "دسترسی ساخت دیتابیس و کاربر در MariaDB را بررسی کن.",
            "starting_container": "ایمیج، شبکه و منابع Docker را بررسی کن.",
            "waiting_health": "لاگ نصب فاکسیما، مهاجرت دیتابیس و وضعیت Nginx را بررسی کن.",
            "checking_webapp": "گواهی HTTPS و مسیردهی وب‌اپ این ربات را بررسی کن.",
            "setting_webhook": telegram_tip(job.get("error")),
        }.get(job.get("failed_stage"), "گزارش سرویس نصب را بررسی کن.")
        await readiness.notify(f"⚠️ نصب ناموفق • سفارش #{inst.id}\nربات: @{inst.bot_username}\n"
                               f"خریدار: {inst.user_id}\nمسیر: /{inst.domain}\n{tip}")
    elif inst.status == "running":
        if notice := getattr(inst, "_commission_notice", None):
            del inst._commission_notice
            uid, amount, balance = notice
            await readiness.notify(f"💰 پورسانت دعوت واریز شد\nمبلغ: {amount:,.0f} تومان\n"
                                   f"موجودی پس از واریز: {balance:,.0f} تومان", recipient=uid)
        if warning := job.get("menu_warning"):
            await readiness.notify(f"⚠️ ربات @{inst.bot_username} فعال شد • سفارش #{inst.id}\n"
                                   f"دکمه منو تأیید نشد.\n{telegram_tip(warning)}")
            await readiness.notify("ربات فعال است. برای تنظیم دکمهٔ منو در @BotFather دستور /setmenubutton "
                                   f"را بفرست، @{inst.bot_username} را انتخاب کن و این آدرس را وارد کن.\n"
                                   f"{inst.meta['miniapp_url']}", recipient=inst.user_id)
        if not chat and (guide := readiness.instance_guide(inst)):
            await readiness.notify(f"✅ ربات آماده است\n{guide}", recipient=inst.user_id)


async def install(sessions, client, iid, request, progress=None):
    try:
        job_id = await client.start_provision(request)
        async with asyncio.timeout(420):
            while True:
                job = await client.get_job(job_id)
                if job["status"] in ("done", "failed"):
                    break
                if progress:
                    await progress(job.get("stage", ""))
                await asyncio.sleep(3)
    except (TimeoutError, ProvisionerError) as exc:
        # Transport errors are ambiguous. Never tear down a possibly healthy instance.
        log.warning("Install %s awaiting reconciliation (%s)", iid, type(exc).__name__)
        await readiness.notify(f"⏳ سفارش #{iid}\nنتیجه نصب هنوز مشخص نیست. ارتباط سرویس نصب را بررسی کن. وضعیت دوباره بررسی می‌شود.")
        return None
    async with sessions.begin() as session:
        inst = await settle(session, iid, job)
    await report_result(inst, job, chat=progress is not None)
    return inst
