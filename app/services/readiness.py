"""Startup and order checks. Never include exception text or secrets in messages."""

import asyncio
import logging
from urllib.parse import urlparse

import httpx
from aiogram import Bot
from cryptography.fernet import Fernet
from redis.asyncio import Redis
from sqlalchemy import select

from app.bot.rich import deliver
from app.core.config import get_settings
from app.db.models import Product
from app.db.session import SessionFactory
from app.provisioner.client import ProvisionerClient

log = logging.getLogger(__name__)
S = get_settings()
TIPS = {
    "menu": "تنظیم خودکار دکمهٔ فروشگاه انجام نشد. راهنمای BotFather را دنبال کن.",
    "postgres": "PostgreSQL و اجرای migrate را بررسی کن.",
    "redis": "اتصال Redis و رمز آن را بررسی کن.",
    "key": "کلید FIELD_ENCRYPTION_KEY نامعتبر است. کلید اصلی را بازیابی کن.",
    "provisioner": "ارتباط با سرویس نصب و کلید داخلی آن را بررسی کن.",
    "docker": "دسترسی سرویس نصب به Docker را بررسی کن.",
    "image": "ایمیج فاکسیما، سرویس‌یار و سیمرغ را با docker compose --profile images build faoxima-image mirza-image simorgh-image بساز.",
    "mariadb": "دسترسی کاربر نصب به MariaDB را بررسی کن.",
    "network": "شبکه‌های edge و customerdata را بررسی کن.",
    "https": "رکورد DNS، گواهی HTTPS، دامنه پنل و پورت‌های ۸۰ و ۴۴۳ را بررسی کن.",
    "webhook": "وب‌هوک قبلی فروشنده هنوز فعال است. پس از بررسی، آن را برای اجرای polling غیرفعال کن.",
    "telegram": "دسترسی سرور به تلگرام و اعتبار توکن فروشنده را بررسی کن.",
    "migration": "آماده‌سازی دیتابیس شکست خورد. گزارش سرویس migrate را بررسی کن.",
}


def guide(username, url):
    return (
        f"مینی‌اپ @{username}\n"
        "آدرس زیر را کپی کن و در تنظیمات همین ربات در BotFather وارد کن.\n"
        f"{url}\n\n"
        "راهنمای BotFather • فعال کردن دکمه پروفایل\n"
        "۱. در @BotFather دستور /mybots را بفرست.\n"
        f"۲. @{username} را انتخاب کن و وارد Bot Settings شو.\n"
        "۳. Configure Mini App و سپس Enable Mini App را بزن.\n"
        "۴. در Edit Mini App URL آدرس بالا را بفرست. اگر قبلاً فعال است، فقط آدرس را ویرایش کن.\n"
        "۵. از پروفایل ربات Open App را بزن. ورود نیاز به اجرای برنامه داخل تلگرام دارد."
    )


def owner_report(username, url, errors):
    text = report(errors)
    if "https" not in errors:
        text += "\n\n" + guide(username, url)
    return text


def miniapp_launch(inst):
    # Telegram must sign initData for the purchased bot, not the seller.
    if inst.status == "running" and inst.bot_username and inst.meta.get("image") in (S.mirza_image, S.simorgh_image):
        return f"https://t.me/{inst.bot_username}"


def instance_guide(inst):
    url = inst.meta.get("miniapp_url")
    if not url and inst.meta.get("job_id") and inst.meta.get("delivery_mode", S.instance_mode) != "polling":
        url = f"https://{S.panel_domain}/{inst.domain}/app/"
    if not url or not inst.bot_username:
        return ""
    text = guide(inst.bot_username, url)
    if inst.meta.get("image") in (S.mirza_image, S.simorgh_image):
        text = "در ربات خریداری‌شده /start را بزن، مراحل عضویت را کامل کن و از دکمهٔ منوی همان ربات مینی‌اپ را باز کن.\n\n" + text
    if inst.meta.get("image") == S.simorgh_image:
        text += "\nتو مالک فروشگاه سیمرغ هستی. در چت ربات /start را بزن و در مدیریت ← اتصال پاسارگارد، آدرس، کلید API و گروه تست را تنظیم کن. فروش نمایندگی را برای هر پلن فعال کن. سفارش‌ها در صف تأیید تو هستند."
    return text


async def notify(text, *, recipient=None):
    ids = {recipient} if recipient else S.owner_ids
    if not ids or not S.telegram_bot_token:
        return
    try:
        async with Bot(S.telegram_bot_token) as bot:
            for uid in ids:
                try:
                    async with asyncio.timeout(7):
                        await deliver(bot, uid, text)
                except Exception as exc:
                    log.warning("Telegram notice unavailable (%s)", type(exc).__name__)
    except ValueError:
        log.warning("Check the seller token")


async def database():
    async with SessionFactory() as session:
        if not await session.scalar(select(Product.id).where(Product.slug == "faoxima")):
            raise RuntimeError


async def redis():
    async with Redis.from_url(S.redis_url) as client:
        await client.ping()


async def public():
    url = S.miniapp_url or f"https://{S.panel_domain}"
    if urlparse(url).scheme != "https" or urlparse(url).hostname != S.panel_domain:
        raise ValueError
    async with httpx.AsyncClient(timeout=5) as client:
        health, page = await asyncio.gather(client.get(url.rstrip("/") + "/health"), client.get(url))
        if (
            health.status_code != 200
            or health.json().get("ok") is not True
            or page.status_code != 200
            or "telegram-web-app.js" not in page.text
        ):
            raise ValueError


async def inspect():
    async def probe(name, fn):
        try:
            async with asyncio.timeout(8):
                result = await fn()
                if name == "provisioner":
                    return [k for k in result["errors"] if k in TIPS]
                return []
        except Exception:
            return [name]

    errors = []
    try:
        Fernet(S.field_encryption_key.encode())
    except (ValueError, TypeError):
        errors.append("key")
    results = await asyncio.gather(
        probe("postgres", database),
        probe("redis", redis),
        probe("provisioner", ProvisionerClient().readiness),
        probe("https", public),
    )
    return errors + [key for group in results for key in group]


def report(errors):
    if errors:
        return "⚠️ بررسی راه‌اندازی فروشنده\n" + "\n".join(f"• {TIPS[key]}" for key in errors)
    return (
        "✅ زیرساخت فروشنده آماده است\n"
        f"دامنه: {S.panel_domain}\nدیتابیس و Redis: متصل\n"
        "سرویس نصب و فاکسیما: آماده\nوب‌اپ فروشنده: HTTPS برقرار است"
    )


async def can_sell():
    errors = await inspect()
    if S.instance_mode == "polling":
        errors = [key for key in errors if key != "https"]
    if not errors:
        return True
    try:
        async with Redis.from_url(S.redis_url, socket_connect_timeout=2) as client:
            if not await client.set("alerts:ready:" + ",".join(errors), "1", nx=True, ex=300):
                return False
    except Exception:
        pass
    await notify(report(errors) + "\nخرید قبل از کسر موجودی متوقف شد.")
    return False


if __name__ == "__main__":
    asyncio.run(notify(report(["migration"])))
