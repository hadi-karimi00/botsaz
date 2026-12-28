"""Instance purchase/finalize logic shared by the sales bot.

Flow (spec S2/S3): validate -> atomic wallet debit (idempotent) -> instance
row (provisioning) -> provisioner job -> success: running (+ referral
commission) / failure: full refund + failed status. The bot drives the
progress UI by polling the provisioner job stage.
"""
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import decrypt, encrypt, fingerprint
from app.db.models import AuditLog, Instance, Plan, Product, User
from app.services import wallet
from app.services.pricing import get_setting


class InvalidOrder(Exception):
    pass


async def owned(session, instance_id, uid, *, lock=False):
    stmt = select(Instance).where(Instance.id == instance_id, Instance.user_id == uid, Instance.status != "deleted")
    inst = await session.scalar(stmt.with_for_update().execution_options(populate_existing=True) if lock else stmt)
    if inst is None:
        raise InvalidOrder("ربات پیدا نشد.")
    return inst


async def runtime_status(inst, client):
    if inst.status == "provisioning":
        return "در حال نصب"
    if inst.status == "failed":
        return "نصب ناموفق"
    state = await client.status(inst.domain)
    return {
        "running": "روشن", "exited": "خاموش", "paused": "متوقف",
        "restarting": "در حال راه‌اندازی مجدد", "created": "در انتظار شروع",
        "missing": "کانتینر پیدا نشد", "dead": "نیازمند بررسی مدیر",
    }.get(state, "نامشخص")


async def manage(session, client, instance_id, uid, action, confirmation=""):
    inst = await owned(session, instance_id, uid, lock=True)
    if action == "delete":
        if inst.status == "provisioning" or not inst.bot_username or confirmation.strip().lstrip("@").lower() != inst.bot_username.lower():
            raise InvalidOrder("نام ربات یا وضعیت حذف معتبر نیست.")
        if inst.status != "failed":
            options = {"sqlite": True} if inst.meta.get("image") == get_settings().pasargad_image else {}
            await client.delete(inst.domain, inst.db_name, inst.db_user, decrypt(inst.db_password_encrypted),
                                backup=True, **options)
        inst.status = "deleted"
        return inst.status
    allowed = {"stop": "running", "restart": "running", "start": "stopped"}
    if allowed.get(action) != inst.status:
        raise InvalidOrder("این عملیات برای وضعیت فعلی ربات مجاز نیست.")
    now = datetime.now(timezone.utc)
    if action != "stop":
        if inst.expires_at and inst.expires_at <= now:
            raise InvalidOrder("ابتدا اشتراک را تمدید کن.")
        if inst.billing_mode == "hourly":
            plan = await session.get(Plan, inst.plan_id)
            if await wallet.get_balance(session, uid) < plan.hourly_price_toman:
                raise InvalidOrder("موجودی کافی نیست.")
    await getattr(client, action)(inst.domain)
    inst.status = "stopped" if action == "stop" else "running"
    return inst.status


async def validate_plan(session, uid, product_id, plan):
    product = await session.get(Product, product_id)
    if (not product or not product.is_active or not plan or not plan.is_active or plan.product_id != product_id
            or plan.kind not in ("trial", "monthly", "hourly")
            or (plan.kind == "monthly" and (plan_price(plan) <= 0 or (plan.months or 0) <= 0))
            or (plan.kind == "hourly" and (plan.hourly_price_toman or 0) <= 0)):
        raise InvalidOrder("پلن انتخابی در دسترس نیست.")
    user = await session.get(User, uid, with_for_update=True, populate_existing=True)
    if not user or user.is_banned or not user.terms_accepted_at:
        raise InvalidOrder("امکان خرید برای این حساب وجود ندارد.")
    if plan.kind == "hourly":
        needed = plan.hourly_price_toman * (plan.min_balance_hours or 48)
        if user.balance_toman < needed:
            raise wallet.InsufficientFunds(f"hourly needs min balance {needed}")
    if plan.kind == "trial" and await session.scalar(select(Instance.id).where(
        Instance.user_id == uid, Instance.status != "failed",
        (Instance.is_trial.is_(True) | Instance.meta["used_trial"].as_boolean())
    )):
        raise InvalidOrder("تست رایگان قبلاً برای حسابت استفاده شده است.")
    return product


class DuplicateToken(Exception):
    pass


def add_months(dt: datetime, months: int) -> datetime:
    from calendar import monthrange
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    day = min(dt.day, monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def plan_price(plan: Plan) -> Decimal:
    if plan.kind == "hourly":
        return Decimal("0")
    return Decimal(plan.price_toman or 0)


def display_price(plan):
    return Decimal(plan.hourly_price_toman or 0) if plan.kind == "hourly" else plan_price(plan)


def compute_expiry(plan: Plan, started: datetime) -> datetime | None:
    if plan.kind == "trial":
        return started + timedelta(hours=int(plan.trial_hours or 6))
    if plan.kind == "monthly":
        return add_months(started, int(plan.months or 1))
    return None  # hourly: billed continuously, no fixed expiry


async def create_purchase(session: AsyncSession, *, user_id: int, product_id: int, plan: Plan,
                          bot_token: str, bot_username: str | None, admin_telegram_id: int,
                          idempotency_key: str) -> Instance:
    if not 0 < admin_telegram_id < 2**52:
        raise InvalidOrder("شناسه ادمین معتبر نیست.")
    product = await validate_plan(session, user_id, product_id, plan)
    fp = fingerprint(bot_token)
    # Serialize claims for the same token across different customers.
    await session.execute(select(func.pg_advisory_xact_lock(int(fp[:15], 16))))
    existing = await session.scalar(select(Instance).where(Instance.bot_token_fingerprint == fp))
    if existing:
        if existing.status not in ("deleted", "failed"):
            raise DuplicateToken("this bot token is already registered to an instance")
        existing.bot_token_fingerprint = f"retired:{existing.id}"
        await session.flush()
    price = plan_price(plan)
    slug = "u-" + secrets.token_hex(10)
    db_name = f"botsaz_{slug.replace('-', '_')}"
    db_user = db_name
    db_password = secrets.token_urlsafe(24)

    charged = False
    if price > 0:
        await wallet.debit(session, user_id, price, "purchase", idempotency_key,
                           ref=slug, meta={"plan_id": plan.id, "kind": plan.kind})
        charged = True

    inst = Instance(
        user_id=user_id, product_id=product_id, plan_id=plan.id,
        status="provisioning", bot_username=bot_username,
        bot_token_encrypted=encrypt(bot_token), bot_token_fingerprint=fp,
        admin_telegram_id=admin_telegram_id, domain=slug,
        node_id=1, container_name=f"fx-{slug}",
        db_name=db_name, db_user=db_user, db_password_encrypted=encrypt(db_password),
        billing_mode=plan.kind, is_trial=(plan.kind == "trial"),
        meta={"image": product.image, "job_id": secrets.token_hex(16), "buy_idempotency_key": idempotency_key, "price_toman": str(price), "charged": charged},
    )
    session.add(inst)
    await session.flush()
    session.add(AuditLog(actor_id=user_id, action="instance.purchase_started", target=slug,
                         meta={"plan_id": plan.id, "price": str(price)}))
    await session.flush()
    return inst


async def finalize_success(session: AsyncSession, instance_id: int, container_id: str | None) -> Instance:
    inst = await session.get(Instance, instance_id, with_for_update=True, populate_existing=True)
    if inst.status != "provisioning":
        return inst
    plan = (await session.execute(select(Plan).where(Plan.id == inst.plan_id))).scalar_one()
    now = datetime.now(timezone.utc)
    inst.status = "running"
    inst.container_id = container_id
    inst.started_at = now
    inst.expires_at = compute_expiry(plan, now)
    inst.last_billed_at = now if plan.kind == "hourly" else inst.last_billed_at
    await session.flush()
    session.add(AuditLog(actor_id=inst.user_id, action="instance.running", target=inst.domain, meta={}))

    # Referral commission: only on real purchases (never trial), idempotent.
    price = Decimal(inst.meta.get("price_toman", "0"))
    if not inst.is_trial and price > 0:
        owner = (await session.execute(select(User).where(User.id == inst.user_id))).scalar_one()
        if owner.ref_by:
            pct = Decimal(await get_setting(session, "referral_percent", "10"))
            commission = (price * pct / Decimal("100")).quantize(Decimal("1"))
            if commission > 0:
                credit = await wallet.credit(session, owner.ref_by, commission, "referral_commission",
                                    f"ref:{inst.id}", ref=inst.domain,
                                    meta={"from_user": inst.user_id, "instance_id": inst.id, "percent": str(pct)})
                # Only the transaction that performed the transition may send a notice.
                inst._commission_notice = (credit.user_id, commission, credit.balance_after)
    await session.flush()
    return inst


async def finalize_failure(session: AsyncSession, instance_id: int, error: str) -> Instance:
    inst = await session.get(Instance, instance_id, with_for_update=True, populate_existing=True)
    if inst.status != "provisioning":
        return inst
    inst.status = "failed"
    await session.flush()
    session.add(AuditLog(actor_id=inst.user_id, action="instance.failed", target=inst.domain,
                         meta={"error": error[:500]}))
    if inst.meta.get("charged"):
        price = Decimal(inst.meta.get("price_toman", "0"))
        if price > 0:
            await wallet.credit(session, inst.user_id, price, "refund", f"refund:{inst.id}",
                                ref=inst.domain, meta={"reason": "provision_failed"})
    await session.flush()
    return inst

async def change_plan(session, client, instance_id, uid, plan_id, key, quoted_price=None):
    inst = await owned(session, instance_id, uid, lock=True)
    if inst.meta.get("change_key") == key:
        return inst
    plan = await session.get(Plan, plan_id)
    converting = inst.is_trial and inst.status in ("expired", "suspended")
    renewing = inst.billing_mode == "monthly" and inst.status in ("running", "stopped", "suspended")
    if not plan or not (converting or renewing) or plan.kind == "trial" or (renewing and plan.kind != "monthly"):
        raise InvalidOrder("تغییر پلن امکان‌پذیر نیست.")
    if quoted_price is not None and Decimal(quoted_price) != display_price(plan):
        raise InvalidOrder("قیمت پلن تغییر کرده است. دوباره انتخاب کن.")
    await validate_plan(session, uid, inst.product_id, plan)
    price = plan_price(plan)
    if price:
        await wallet.debit(session, uid, price, "renewal" if renewing else "purchase", key, ref=inst.domain)
    now = datetime.now(timezone.utc)
    base = max(now, inst.expires_at or now)
    if inst.status in ("expired", "suspended"):
        await client.start(inst.domain)
        inst.status = "running"
    inst.plan_id = plan.id
    inst.billing_mode = plan.kind
    inst.is_trial = False
    inst.expires_at = compute_expiry(plan, base)
    inst.last_billed_at = now if plan.kind == "hourly" else None
    inst.meta = {k: v for k, v in inst.meta.items() if not k.startswith("reminded_") and k not in ("grace_until", "suspend_reason")}
    inst.meta.update(change_key=key, price_toman=str(price), used_trial=converting or inst.meta.get("used_trial", False))
    return inst
