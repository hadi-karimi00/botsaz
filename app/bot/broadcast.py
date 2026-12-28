"""Owner-approved Telegram campaigns. Never enqueue until the owner sees the preview."""

import asyncio
import time

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from sqlalchemy import select

from app.bot import admin
from app.bot.keyboards import btn_blue as btn, btn_green, btn_red
from app.bot.rich import deliver
from app.core.config import get_settings
from app.db.models import AuditLog, Campaign, Instance, User
from app.db.session import SessionFactory
from app.services.instances import InvalidOrder

GROUPS = {
    "all": "همه کاربران",
    "active": "ربات فعال",
    "expired": "اشتراک منقضی",
    "trial": "تست رایگان",
    "paid": "خریداران",
    "new": "بدون خرید",
    "faoxima": "فاکسیما",
    "pasargad": "پنل‌ساز پاسارگاد",
    "mirza": "سرویس‌یار",
}
STATUS = {
    "draft": "پیش‌نمایش",
    "sending": "در حال ارسال",
    "paused": "متوقف",
    "cancelled": "لغو شده",
    "done": "پایان ارسال",
}


def audience(group):
    from app.db.models import Product

    users = select(User.id).where(
        User.is_banned.is_(False), User.terms_accepted_at.is_not(None)
    )
    orders = select(Instance.user_id).where(
        Instance.status.notin_(["failed", "provisioning"])
    )
    paid = orders.where(Instance.is_trial.is_(False))
    if group.startswith("user-"):
        return users.where(User.id == int(group[5:]))
    if group == "all":
        return users
    if group == "new":
        return users.where(~User.id.in_(paid))
    if group in ("faoxima", "mirza", "pasargad"):
        orders = orders.join(Product).where(
            Product.slug == group, Instance.status != "deleted"
        )
    elif group == "paid":
        orders = paid
    elif group == "trial":
        orders = orders.where(Instance.is_trial.is_(True))
    elif group in ("active", "expired"):
        orders = orders.where(
            Instance.status == ("running" if group == "active" else "expired")
        )
    else:
        raise InvalidOrder("گروه نامعتبر است.")
    return users.where(User.id.in_(orders))


def report(job):
    return (
        f"ارسال #{job.id} • {STATUS[job.status]}\nمخاطب: {GROUPS.get(job.audience, job.audience)}"
        f"\nروش: {'کپی' if job.mode == 'copy' else 'فوروارد'}\nتعداد: {len(job.recipients)}"
        f"\nموفق: {job.sent}\nناموفق: {job.failed}\nرد شده: {job.skipped}"
        f"\nباقی‌مانده: {len(job.recipients) - job.sent - job.failed - job.skipped}"
    )


def controls(job):
    rows = []
    if job.status in ("draft", "paused"):
        rows.append(
            [
                btn_green(
                    "تأیید ارسال" if job.status == "draft" else "ادامه",
                    f"bc:send:{job.id}",
                )
            ]
        )
    if job.status == "sending":
        rows.append(
            [
                btn("توقف موقت", f"bc:pause:{job.id}"),
                btn("به‌روزرسانی", f"bc:view:{job.id}"),
            ]
        )
    if job.status not in ("cancelled", "done"):
        rows.append([btn_red("لغو ارسال", f"bc:cancel:{job.id}")])
    return admin.screen(report(job), rows, "bc:home")


async def view(s, uid, data):
    admin.require_owner(uid)
    _, action, *args = data.split(":")
    if action == "home":
        rows = [[btn(title, f"bc:pick:{k}")] for k, title in GROUPS.items()]
        recent = await s.scalars(
            select(Campaign)
            .where(Campaign.owner == uid)
            .order_by(Campaign.id.desc())
            .limit(6)
        )
        for job in recent:
            rows.append(
                [
                    btn(
                        f"#{job.id} • {STATUS[job.status]} • {job.sent}/{len(job.recipients)}",
                        f"bc:view:{job.id}",
                    )
                ]
            )
        return admin.screen(
            "ارسال همگانی\nگروه مخاطبان را انتخاب کن. کاربران مسدود پیام نمی‌گیرند.",
            rows,
        )
    if action == "pick":
        group = args[0]
        return admin.screen(
            "روش ارسال را انتخاب کن.",
            [
                [
                    btn("کپی بدون نام", f"bc:copy:{group}"),
                    btn("فوروارد", f"bc:forward:{group}"),
                ]
            ],
            "bc:home",
        )
    if action in ("copy", "forward"):
        return admin.screen(
            "یک پیام متنی، عکس، ویدیو یا فایل بفرست. قبل از ارسال پیش‌نمایش می‌بینی.",
            [],
            "bc:home",
            {"step": "campaign", "group": args[0], "mode": action},
        )
    job = await s.get(Campaign, int(args[0]), with_for_update=True)
    if not job or job.owner != uid:
        raise InvalidOrder("ارسال پیدا نشد.")
    if action != "view":
        transitions = {
            "send": (("draft", "paused"), "sending"),
            "pause": (("sending",), "paused"),
            "cancel": (("draft", "sending", "paused"), "cancelled"),
        }
        allowed, new = transitions[action]
        if job.status in allowed:
            job.status = new
            s.add(
                AuditLog(
                    actor_id=uid,
                    action=f"campaign.{new}",
                    target=str(job.id),
                    meta={"count": len(job.recipients)},
                )
            )
    return controls(job)


async def preview(bot, message, uid, state):
    admin.require_owner(uid)
    async with SessionFactory.begin() as s:
        ids = list(await s.scalars(audience(state["group"]).order_by(User.id)))
        if not ids:
            return admin.screen("در این گروه مخاطبی وجود ندارد.", [], "bc:home")
        fn = bot.copy_message if state["mode"] == "copy" else bot.forward_message
        try:
            copy = await fn(uid, uid, message.message_id)
        except (TelegramBadRequest, TelegramForbiddenError):
            return admin.screen(
                "این پیام قابل ارسال نیست. یک پیام دیگر انتخاب کن.", [], "bc:home"
            )
        job = Campaign(
            owner=uid,
            source=copy.message_id,
            audience=state["group"],
            mode=state["mode"],
            recipients=ids,
        )
        s.add(job)
        await s.flush()
        return controls(job)


async def batch(bot, sessions):
    for _ in range(40):
        async with sessions.begin() as s:
            job = await s.scalar(
                select(Campaign)
                .where(
                    Campaign.status == "sending", Campaign.retry_at <= int(time.time())
                )
                .order_by(Campaign.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not job:
                return
            operator = await s.get(User, job.owner)
            if (
                job.owner not in get_settings().owner_ids
                or not operator
                or operator.is_banned
            ):
                job.status = "paused"
                return
            i = job.sent + job.failed + job.skipped
            target = job.recipients[i]
            user = await s.get(User, target)
            if not user or user.is_banned or not user.terms_accepted_at:
                job.skipped += 1
            else:
                fn = bot.copy_message if job.mode == "copy" else bot.forward_message
                try:
                    await fn(target, job.owner, job.source, request_timeout=8)
                    job.sent += 1
                except TelegramRetryAfter as exc:
                    job.retry_at = int(time.time()) + exc.retry_after + 1
                    return
                except (TelegramForbiddenError, TelegramBadRequest):
                    job.failed += 1
            if i + 1 == len(job.recipients):
                job.status = "done"
        if job.status == "done":
            await deliver(bot, job.owner, report(job))
            return
        await asyncio.sleep(0.08)


async def campaign_tick(ctx):
    async with Bot(get_settings().telegram_bot_token) as bot:
        await batch(bot, SessionFactory)
