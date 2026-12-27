"""Owner-only Telegram screens. Mutations require an expiring confirmation."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from secrets import token_hex

from sqlalchemy import func, select

from app.bot.keyboards import btn_blue as button
from app.bot.keyboards import btn_red, markup
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    Instance,
    Payment,
    Plan,
    Product,
    Setting,
    Transaction,
    User,
)
from app.services import instances, wallet
from app.services.pricing import get_setting

PAGE = 8
LABEL = {
    "ban": "مسدود کردن حساب",
    "unban": "رفع مسدودی",
    "wallet": "اصلاح موجودی دلاری",
    "start": "روشن کردن",
    "stop": "خاموش کردن",
    "restart": "راه‌اندازی مجدد",
    "delete": "حذف دائمی پس از بکاپ",
    "extend": "افزودن روز به اشتراک ماهانه",
    "price": "تغییر قیمت دلاری",
    "enable": "فعال کردن پلن",
    "disable": "توقف فروش پلن",
    "open": "فعال کردن فروش",
    "close": "توقف فروش",
    "grace": "روزهای مهلت تمدید",
    "referral": "درصد پورسانت",
    "support": "شناسه پشتیبانی",
    "card": "شماره کارت",
}
SETTINGS = {
    "grace": "grace_days",
    "referral": "referral_percent",
    "support": "support_username",
    "card": "manual_card_number",
}
STATUS = {
    "running": "فعال",
    "stopped": "خاموش",
    "suspended": "تعلیق",
    "expired": "منقضی",
    "failed": "نصب ناموفق",
    "provisioning": "در حال نصب",
    "deleted": "حذف‌شده",
}


def require_owner(uid):
    if uid not in get_settings().owner_ids:
        raise instances.InvalidOrder("دسترسی ندارید.")


def money(amount):
    return format(Decimal(amount), "f").rstrip("0").rstrip(".") if "." in str(amount) else str(amount)


def plan_label(plan):
    if plan.kind == "monthly":
        return f"{plan.months} ماهه • {money(plan.price_usd)} دلار"
    if plan.kind == "hourly":
        return f"ساعتی • {money(plan.hourly_price_usd)} دلار"
    return f"آزمایشی • {plan.trial_hours} ساعت"


def screen(text, rows, back="admin:stats", state=None):
    return text, markup(rows + [[btn_red("بازگشت", back)]]), state


async def load(session, model, key, lock=False):
    row = await session.get(model, key, with_for_update=lock)
    if row is None:
        raise instances.InvalidOrder("موردی پیدا نشد.")
    return row


def confirmation(action, target, label, value, back):
    nonce = token_hex(8)
    state = {
        "step": "admin_confirm",
        "action": action,
        "target": target,
        "value": value,
        "idempotency_key": f"admin:{nonce}",
    }
    text = f"تأیید عملیات\n{LABEL[action]}\n{label}"
    if value:
        text += f"\nمقدار: {value}"
    return screen(text, [[btn_red("تأیید نهایی", f"admin:apply:{nonce}")]], back, state)


async def view(s, uid, data):
    require_owner(uid)
    _, kind, *args = data.split(":")
    if kind in ("users", "bots", "audit", "payments", "ledger"):
        page = max(0, int(args[0])) if args else 0
        owner = int(args[1]) if len(args) > 1 else 0
        model, title = {
            "users": (User, "کاربران"),
            "bots": (Instance, "ربات‌ها"),
            "audit": (AuditLog, "گزارش عملیات"),
            "payments": (Payment, "رسیدهای در انتظار"),
            "ledger": (Transaction, "تراکنش‌ها"),
        }[kind]
        stmt = select(model)
        if kind == "payments":
            stmt = stmt.where(Payment.status == "awaiting_approval")
        if kind == "bots":
            stmt = stmt.where(Instance.status != "deleted")
        if owner and kind in ("bots", "ledger"):
            stmt = stmt.where(model.user_id == owner)
        items = (await s.scalars(stmt.order_by(model.id.desc()).offset(page * PAGE).limit(PAGE + 1))).all()
        lines = [f"{title} • صفحه {page + 1}"]
        rows = []
        if not items:
            lines.append("موردی پیدا نشد.")
        for item in items[:PAGE]:
            if kind == "users":
                mark = "⛔ " if item.is_banned else ""
                rows.append([button(f"{mark}{item.id} • {item.username or 'بدون نام'}", f"admin:user:{item.id}")])
            elif kind == "bots":
                rows.append(
                    [
                        button(
                            f"@{item.bot_username} • {STATUS.get(item.status, item.status)}",
                            f"admin:bot:{item.id}",
                        )
                    ]
                )
            elif kind == "payments":
                rows.append(
                    [
                        button(
                            f"#{item.id} • {item.user_id} • {money(item.amount_usd)} دلار",
                            f"payment:view:{item.id}",
                        )
                    ]
                )
            elif kind == "ledger":
                lines.append(f"{item.created_at:%m/%d %H:%M} UTC • {item.type} • {money(item.amount_usd)} دلار")
            else:
                lines.append(f"{item.created_at:%m/%d %H:%M} UTC • {item.actor_id}\n{item.action} • {item.target}")
        nav = []
        if page:
            nav.append(button("قبلی", f"admin:{kind}:{page - 1}:{owner}"))
        if len(items) > PAGE:
            nav.append(button("بعدی", f"admin:{kind}:{page + 1}:{owner}"))
        if nav:
            rows.append(nav)
        return screen("\n".join(lines), rows, f"admin:user:{owner}" if owner else "admin:stats")

    if kind == "search":
        return screen(
            "شناسه عددی کاربر یا نام کاربری ربات یا کاربر را بفرست.",
            [],
            state={"step": "admin_input", "action": "search"},
        )
    if kind == "settings":
        product = (await s.scalars(select(Product).where(Product.slug == "faoxima"))).one()
        action = "close" if product.is_active else "open"
        rows = [[button(LABEL[action], f"admin:ask:{action}:{product.id}")]]
        lines = ["تنظیمات فروشنده", f"فروش فاکسیما: {'فعال' if product.is_active else 'متوقف'}"]
        for key, name in SETTINGS.items():
            value = await get_setting(s, name, getattr(get_settings(), name, "—") or "—")
            if key == "card" and len(value) > 4:
                value = "•••• " + value[-4:]
            rows.append([button(f"{LABEL[key]} • {value}", f"admin:ask:{key}:0")])
        plans = await s.scalars(select(Plan).where(Plan.product_id == product.id).order_by(Plan.sort_order))
        for plan in plans:
            label = ("✅ " if plan.is_active else "⛔ ") + plan_label(plan)
            rows.append([button(label, f"admin:plan:{plan.id}")])
        return screen("\n".join(lines), rows)

    target = int(args[-1])
    if kind == "plan":
        plan = await load(s, Plan, target)
        action = "disable" if plan.is_active else "enable"
        rows = [[button(LABEL[action], f"admin:ask:{action}:{target}")]]
        if plan.kind != "trial":
            rows.append([button(LABEL["price"], f"admin:ask:price:{target}")])
        return screen(plan_label(plan), rows, "admin:settings")
    if kind == "user":
        user = await load(s, User, target)
        count = await s.scalar(
            select(func.count())
            .select_from(Instance)
            .where(Instance.user_id == target, Instance.status != "deleted")
        )
        text = (
            f"کاربر {target} • {user.username or '—'}\nعضویت: {user.created_at:%Y-%m-%d}\n"
            f"موجودی: {money(user.balance_usd)} دلار\nتعداد ربات‌ها: {count}\n"
            f"وضعیت: {'مسدود' if user.is_banned else 'فعال'}"
        )
        rows = [
            [button("ربات‌ها", f"admin:bots:0:{target}"), button("تراکنش‌ها", f"admin:ledger:0:{target}")],
            [button(LABEL["wallet"], f"admin:ask:wallet:{target}")],
        ]
        if target not in get_settings().owner_ids:
            action = "unban" if user.is_banned else "ban"
            rows.append([btn_red(LABEL[action], f"admin:ask:{action}:{target}")])
        return screen(text, rows, "admin:users")
    if kind == "bot":
        inst = await load(s, Instance, target)
        expiry = inst.expires_at.strftime("%Y-%m-%d %H:%M UTC") if inst.expires_at else "—"
        text = (
            f"ربات #{target} • @{inst.bot_username}\nمالک: {inst.user_id}\n"
            f"وضعیت: {STATUS.get(inst.status, inst.status)}\nانقضا: {expiry}\n"
            f"پلن: {plan_label(await load(s, Plan, inst.plan_id))}\nمسیر: /{inst.domain}"
        )
        rows = [[button("مالک ربات", f"admin:user:{inst.user_id}")]]
        actions = {"running": ["stop", "restart"], "stopped": ["start"]}.get(inst.status, [])
        if inst.billing_mode == "monthly" and inst.status in ("running", "stopped", "suspended"):
            actions.append("extend")
        if inst.status not in ("provisioning", "deleted"):
            actions.append("delete")
        for action in actions:
            style = btn_red if action == "delete" else button
            rows.append([style(LABEL[action], f"admin:ask:{action}:{target}")])
        return screen(text, rows, "admin:bots")

    if kind != "ask" or args[0] not in LABEL:
        raise instances.InvalidOrder("درخواست نامعتبر است.")
    action = args[0]
    back = "admin:settings"
    if action in ("wallet", "ban", "unban"):
        user = await load(s, User, target)
        label, back = f"کاربر {user.id} • {user.username or '—'}", f"admin:user:{target}"
    elif action in ("price", "enable", "disable"):
        label = plan_label(await load(s, Plan, target))
    elif action in SETTINGS or action in ("open", "close"):
        label = "تنظیمات فروشنده"
    else:
        inst = await load(s, Instance, target)
        label, back = f"@{inst.bot_username} • مالک {inst.user_id}", f"admin:bot:{target}"
    if action in (*SETTINGS, "wallet", "price", "extend", "delete"):
        prompt = {
            "wallet": "مبلغ دلاری با علامت مثبت یا منفی را بفرست.",
            "delete": "برای حذف دائمی، نام کاربری دقیق ربات را بفرست.",
            "price": "قیمت جدید به دلار را بفرست. نرخ ساعتی برای ربات‌های موجود هم اعمال می‌شود.",
            "support": "نام کاربری پشتیبانی را با @ بفرست.",
        }.get(action, "مقدار جدید را بفرست.")
        return screen(
            f"{label}\n{LABEL[action]}\n{prompt}",
            [],
            back,
            {"step": "admin_input", "action": action, "target": target, "label": label, "back": back},
        )
    return confirmation(action, target, label, "", back)


async def read_input(s, uid, state, value):
    import re

    require_owner(uid)
    action = state["action"]
    value = value.strip()
    if action == "search":
        name = value.lstrip("@").lower()
        if name.isdecimal() and len(name) <= 16:
            return await view(s, uid, f"admin:user:{int(name)}")
        rows = []
        for model, column, kind, title in (
            (User, User.username, "user", "کاربر"),
            (Instance, Instance.bot_username, "bot", "ربات"),
        ):
            matches = await s.scalars(
                select(model.id).where(func.lower(column) == name).order_by(model.id.desc()).limit(8)
            )
            rows.extend([[button(f"{title} #{i}", f"admin:{kind}:{i}")] for i in matches])
        return screen("نتیجه جستجو" if rows else "موردی پیدا نشد.", rows)
    valid = False
    if action in ("price", "wallet"):
        if re.fullmatch(r"[+-]?[0-9]{1,7}(?:\.[0-9]{1,8})?", value):
            valid = Decimal(value) != 0 and (action == "wallet" or Decimal(value) > 0)
    elif action in ("grace", "referral", "extend"):
        valid = (
            value.isdecimal()
            and len(value) <= 4
            and (0 if action == "referral" else 1)
            <= int(value)
            <= {"grace": 365, "referral": 100, "extend": 3650}[action]
        )
    elif action == "support":
        valid = re.fullmatch(r"@[A-Za-z0-9_]{5,32}", value)
    elif action == "card":
        value = value.replace(" ", "").replace("-", "")
        valid = value.isdecimal() and len(value) == 16
    elif action == "delete":
        inst = await load(s, Instance, state["target"])
        valid = value.lstrip("@").lower() == (inst.bot_username or "").lower() and bool(inst.bot_username)
    if not valid:
        raise instances.InvalidOrder("مقدار نامعتبر است. دوباره بفرست.")
    return confirmation(action, state["target"], state["label"], value, state["back"])


async def apply(s, client, uid, state):
    require_owner(uid)
    action, target, value = state["action"], state["target"], state["value"]
    key = state["idempotency_key"]
    if action in ("ban", "unban"):
        if target in get_settings().owner_ids:
            raise instances.InvalidOrder("مسدود کردن مالک مجاز نیست.")
        user = await load(s, User, target, True)
        user.is_banned = action == "ban"
    elif action == "wallet":
        amount = Decimal(value)
        change = wallet.credit if amount > 0 else wallet.debit
        await change(s, target, abs(amount), "admin_adjust", key, meta={"actor": uid})
    elif action in ("price", "enable", "disable"):
        plan = await load(s, Plan, target, True)
        if action != "price":
            plan.is_active = action == "enable"
        elif plan.kind == "hourly":
            plan.hourly_price_usd = Decimal(value)
        elif plan.kind == "monthly":
            plan.price_usd = Decimal(value)
        else:
            raise instances.InvalidOrder("قیمت پلن آزمایشی قابل تغییر نیست.")
    elif action in ("open", "close"):
        product = await load(s, Product, target, True)
        product.is_active = action == "open"
    elif action in SETTINGS:
        await s.merge(Setting(key=SETTINGS[action], value=value))
    else:
        inst = await load(s, Instance, target, True)
        if action == "extend":
            if inst.billing_mode != "monthly" or inst.status not in ("running", "stopped", "suspended"):
                raise instances.InvalidOrder("تمدید مجاز نیست.")
            if inst.status == "suspended":
                await client.start(inst.domain)
                inst.status = "running"
            now = datetime.now(UTC)
            inst.expires_at = max(inst.expires_at or now, now) + timedelta(days=int(value))
            inst.meta = {
                k: v
                for k, v in inst.meta.items()
                if not k.startswith("reminded_") and k not in ("grace_until", "suspend_reason")
            }
        else:
            await instances.manage(s, client, target, inst.user_id, action, value)
    s.add(
        AuditLog(
            actor_id=uid,
            action="admin." + action,
            target=str(target),
            meta={"operation": key, "value": "***" if action == "card" else value},
        )
    )
