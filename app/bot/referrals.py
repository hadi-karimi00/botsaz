"""Seller invite links and reports. Only wallet credits count as rewards."""

from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from aiogram.types import CopyTextButton, InlineKeyboardButton
from jdatetime import datetime as jalali
from sqlalchemy import func, select

from app.bot import keyboards as kb
from app.db.models import Transaction as Tx
from app.db.models import User
from app.services.pricing import get_setting

PAGE = 6
REWARD = Tx.type == "referral_commission"
HOME = "menu:referral"


async def invite_link(session, uid, username):
    user = await session.get(User, uid, with_for_update=True, populate_existing=True)
    if not user.invite_code:
        user.invite_code = token_urlsafe(16)
        await session.flush()
    return f"https://t.me/{username}?start=r_{user.invite_code}"


async def dashboard(session, uid, username):
    link = await invite_link(session, uid, username)
    percent = await get_setting(session, "referral_percent", "10")
    joined = await session.scalar(select(func.count(User.id)).where(User.ref_by == uid))
    since = datetime.now(UTC) - timedelta(days=30)
    buyers, count, total, recent = (
        await session.execute(
            select(
                func.count(func.distinct(Tx.meta["from_user"].astext)),
                func.count(Tx.id),
                func.sum(Tx.amount_toman),
                func.sum(Tx.amount_toman).filter(Tx.created_at >= since),
            ).where(REWARD, Tx.user_id == uid)
        )
    ).one()
    rate = f"{100 * buyers / joined:.1f}٪" if joined else "—"
    text = (
        "🎁 دعوت دوستان و کسب درآمد\n"
        f"سهم شما: {percent}٪\nدعوت‌های ثبت‌شده: {joined:,}\nخریداران دارای پورسانت: {buyers:,}\n"
        f"نرخ تبدیل: {rate}\nخریدهای پورسانت‌دار: {count:,}\n"
        f"درآمد ۳۰ روز اخیر: {recent or 0:,.0f} تومان\nکل واریزی: {total or 0:,.0f} تومان\n"
        "لینک اختصاصی شما\n" + link
    )
    if not int(percent):
        text += "\nپرداخت پورسانت فعلاً غیرفعال است."
    share = "https://t.me/share/url?" + urlencode(
        {
            "url": link,
            "text": "ربات تلگرامت رو بدون تهیهٔ هاست و کدنویسی راه‌اندازی کن 🤖",
        }
    )
    return text, kb.markup(
        [
            [
                kb.btn_url("📨 ارسال دعوت", share),
                InlineKeyboardButton(
                    text="📋 کپی لینک", copy_text=CopyTextButton(text=link)
                ),
            ],
            [kb.btn_green("دریافت پیام آمادهٔ دعوت", "ref:banner")],
            [
                kb.btn_blue("👥 دعوت‌ها", "ref:joined:0"),
                kb.btn_blue("💰 واریزی‌ها", "ref:credits:0"),
            ],
            [kb.btn_blue("شرایط پورسانت", "ref:rules"), kb.btn_blue("تازه‌سازی", HOME)],
            [kb.btn_red("بازگشت", "menu:home")],
        ]
    )


async def history(session, uid, kind, page):
    if kind == "joined":
        title = "👥 تاریخ عضویت دعوت‌شده‌ها"
        stmt = (
            select(User.created_at, User.terms_accepted_at)
            .where(User.ref_by == uid)
            .order_by(User.created_at.desc(), User.id.desc())
        )
    else:
        title = "💰 واریزی‌های پورسانت"
        stmt = (
            select(Tx.created_at, Tx.amount_toman)
            .where(REWARD, Tx.user_id == uid)
            .order_by(Tx.id.desc())
        )
    records = (await session.execute(stmt.offset(page * PAGE).limit(PAGE + 1))).all()
    lines = [title, f"صفحهٔ {page + 1} • به وقت تهران"]
    for i, (created, value) in enumerate(records[:PAGE], page * PAGE + 1):
        date = jalali.fromgregorian(
            datetime=created.astimezone(ZoneInfo("Asia/Tehran"))
        )
        label = (
            ("قوانین پذیرفته شد" if value else "در انتظار پذیرش")
            if kind == "joined"
            else f"{value:,.0f} تومان"
        )
        lines.append(f"{i} • {date.strftime('%Y/%m/%d %H:%M')}: {label}")
    if not records:
        lines.append("هنوز موردی برای نمایش وجود ندارد.")
    nav = []
    if page:
        nav.append(kb.btn_blue("قبلی", f"ref:{kind}:{page - 1}"))
    if len(records) > PAGE:
        nav.append(kb.btn_blue("بعدی", f"ref:{kind}:{page + 1}"))
    return "\n".join(lines), kb.markup(
        ([nav] if nav else []) + [[kb.btn_red("بازگشت", HOME)]]
    )


async def overview(session):
    joined = await session.scalar(
        select(func.count(User.id)).where(User.ref_by.is_not(None))
    )
    count, total = (
        await session.execute(
            select(func.count(Tx.id), func.sum(Tx.amount_toman)).where(REWARD)
        )
    ).one()
    amount = func.sum(Tx.amount_toman)
    best = await session.execute(
        select(Tx.user_id, amount)
        .where(REWARD)
        .group_by(Tx.user_id)
        .order_by(amount.desc(), Tx.user_id)
        .limit(10)
    )
    pct = await get_setting(session, "referral_percent", "10")
    title = (
        f"📊 گزارش دعوت‌ها\nعضویت با دعوت: {joined:,}\nواریزی‌ها: {count:,}\n"
        f"جمع پورسانت: {total or 0:,.0f} تومان\nبرترین دعوت‌کنندگان بر اساس درآمد"
    )
    rows = [
        [kb.btn_blue(f"{uid} • {earned:,.0f} تومان", f"admin:user:{uid}")]
        for uid, earned in best
    ]
    rows.append([kb.btn_blue(f"تغییر پورسانت • {pct}٪", "admin:ask:referral:0")])
    return title, rows
