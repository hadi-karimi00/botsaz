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
        "image": settings.product_image,
        "delivery_mode": settings.instance_mode,
        "domain": settings.panel_domain if settings.instance_mode != "polling" else None,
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


async def report_result(inst, job, *, chat=False):
    if inst.status == "failed":
        tip = {
            "creating_db": "دسترسی ساخت دیتابیس و کاربر در MariaDB را بررسی کن.",
            "starting_container": "ایمیج، شبکه و منابع Docker را بررسی کن.",
            "waiting_health": "لاگ نصب فاکسیما، مهاجرت دیتابیس و وضعیت Nginx را بررسی کن.",
            "checking_webapp": "گواهی HTTPS و مسیردهی وب‌اپ این ربات را بررسی کن.",
            "setting_webhook": "اتصال به تلگرام و ثبت وب‌هوک و دکمه منو را بررسی کن.",
        }.get(job.get("failed_stage"), "گزارش سرویس نصب را بررسی کن.")
        await readiness.notify(f"⚠️ نصب ناموفق • سفارش #{inst.id}\nربات: @{inst.bot_username}\n"
                               f"خریدار: {inst.user_id}\nمسیر: /{inst.domain}\n{tip}")
    elif inst.status == "running" and not chat and (guide := readiness.instance_guide(inst)):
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
