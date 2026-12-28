"""Platform API + Mini App backend (spec S12).

Auth: Telegram WebApp initData validated server-side
(secret = HMAC_SHA256(key="WebAppData", msg=bot_token);
check_string = sorted `key=value` lines; hash compared in constant time;
auth_date freshness enforced). The user id is taken ONLY from validated
initData, never from the request body.
"""
import asyncio
import hashlib
import hmac as hmac_mod
import json
import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs

import httpx
from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
from fastapi import Depends, FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select

from app.bot.rich import deliver
from app.core.config import get_settings
from app.db.models import Instance, Plan, Product, User
from app.db.session import SessionFactory
from app.provisioner.client import ProvisionerClient, ProvisionerError
from app.services import instances as inst_svc
from app.services import payments as pay_svc
from app.services import provisioning, readiness
from app.services import wallet as wallet_svc
from app.services.pricing import CATALOG, get_setting, list_plans

S = get_settings()
STATIC_DIR = Path(__file__).resolve().parent / "static"
RECEIPT_DIR = Path(os.environ.get("RECEIPT_DIR", "/app/data/receipts"))
provisioner = ProvisionerClient()
app = FastAPI(title="botsaz-api")
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,40}$")
MAX_INITDATA_AGE = 86400


# ── initData auth ─────────────────────────────────────────────────────────────

def validate_init_data(init_data: str, bot_token: str) -> dict:
    parsed = parse_qs(init_data, keep_blank_values=True)
    if not bot_token or any(len(v) != 1 for v in parsed.values()):
        raise HTTPException(401, "invalid initData")
    received_hash = (parsed.pop("hash", [None])[0] or "")
    if not re.fullmatch(r"[a-f0-9]{64}", received_hash):
        raise HTTPException(status_code=401, detail="invalid initData")
    check_string = "\n".join(f"{k}={v[0]}" for k, v in sorted(parsed.items()))
    secret = hmac_mod.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac_mod.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac_mod.compare_digest(expected, received_hash):
        raise HTTPException(status_code=401, detail="invalid initData hash")
    try:
        auth_date = int(parsed["auth_date"][0])
    except (KeyError, IndexError, ValueError):
        raise HTTPException(status_code=401, detail="missing auth_date")
    if abs(time.time() - auth_date) > MAX_INITDATA_AGE:
        raise HTTPException(status_code=401, detail="initData expired")
    try:
        user = json.loads(parsed["user"][0])
        if not isinstance(user, dict) or type(user.get("id")) is not int or not 0 < user["id"] < 2**52:
            raise HTTPException(401, "invalid user")
        return user
    except (KeyError, IndexError, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="missing user in initData")


async def current_user(authorization: str = Header(default="")) -> User:
    init_data = authorization.removeprefix("tma ").strip()
    if not init_data:
        raise HTTPException(status_code=401, detail="missing Authorization")
    tg_user = validate_init_data(init_data, S.telegram_bot_token)
    uid = int(tg_user["id"])
    async with SessionFactory() as session, session.begin():
        user = (await session.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if user is None:
            user = User(id=uid, username=tg_user.get("username"), first_name=tg_user.get("first_name"),
                        balance_toman=Decimal("0"))
            session.add(user)
            await session.flush()
        if user.is_banned:
            raise HTTPException(403, "account disabled")
        return user


def require_terms(user: User) -> None:
    if user.terms_accepted_at is None:
        raise HTTPException(status_code=403, detail="terms not accepted")


# ── helpers ───────────────────────────────────────────────────────────────────

def plan_label(plan: Plan) -> str:
    if plan.kind == "monthly":
        return f"{plan.months} ماهه"
    if plan.kind == "trial":
        return "تست رایگان"
    return "ساعتی"


def instance_view(inst: Instance, plan: Plan | None) -> dict:
    return {
        "id": inst.id, "bot_username": inst.bot_username, "status": inst.status,
        "billing_mode": inst.billing_mode, "is_trial": inst.is_trial,
        "plan_label": plan_label(plan) if plan else inst.billing_mode,
        "domain": inst.domain,
        "miniapp_launch": readiness.miniapp_launch(inst),
        "miniapp_guide": readiness.instance_guide(inst) if inst.status == "running" else "",
        "expires_at": inst.expires_at.isoformat() if inst.expires_at else None,
        "created_at": inst.created_at.isoformat() if inst.created_at else None,
    }


async def _notify_owners_receipt(payment_id: int, user_id: int, amount: Decimal,
                                 file_bytes: bytes, filename: str, content_type: str) -> None:
    caption = f"پرداخت جدید در انتظار تأیید\nشماره پرداخت: #{payment_id}\nکاربر: {user_id}\nمبلغ: {amount} تومان"
    markup = {"inline_keyboard": [[
        {"text": "تأیید پرداخت", "callback_data": f"payment:approve:{payment_id}", "style": "success"},
        {"text": "رد پرداخت", "callback_data": f"payment:reject:{payment_id}", "style": "danger"},
    ]]}
    for oid in S.owner_ids:
        try:
            async with Bot(S.telegram_bot_token) as bot:
                await deliver(bot, oid, caption, InlineKeyboardMarkup.model_validate(markup),
                              media=("photo", BufferedInputFile(file_bytes, filename=filename)))
        except Exception as exc:
            print(f"[api] owner receipt notify failed: {type(exc).__name__}", flush=True)


# ── endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/me")
async def me(user: User = Depends(current_user)) -> dict:
    async with SessionFactory() as session:
        support = await get_setting(session, "support_username", S.support_username)
        preset = int(await get_setting(session, "preset", "199000"))
        items = list(await session.scalars(select(Instance.status).where(
            Instance.user_id == user.id, Instance.status.notin_(["deleted", "failed"]))))
    return {
        "telegram_id": user.id, "username": user.username,
        "balance_toman": str(user.balance_toman),
        "terms_accepted": user.terms_accepted_at is not None,
        "support_username": support, "preset": preset, "active": items.count("running"), "total": len(items),
        "instance_mode": S.instance_mode,
    }


@app.post("/api/terms/accept")
async def accept_terms(user: User = Depends(current_user)) -> dict:
    from datetime import datetime, timezone

    async with SessionFactory() as session, session.begin():
        row = (await session.execute(select(User).where(User.id == user.id))).scalar_one()
        if row.terms_accepted_at is None:
            row.terms_accepted_at = datetime.now(timezone.utc)
    return {"ok": True}


@app.get("/api/catalog")
async def catalog(user: User = Depends(current_user)) -> list:
    require_terms(user)
    async with SessionFactory() as session:
        products = (await session.execute(
            select(Product).where(Product.is_active.is_(True)).order_by(Product.id)
        )).scalars().all()
        out = []
        for p in products:
            plans = []
            for kind in ("monthly", "hourly", "trial"):
                for pl in await list_plans(session, p.id, kind):
                    plans.append({
                        "id": pl.id, "kind": pl.kind, "months": pl.months,
                        "trial_hours": pl.trial_hours,
                        "price_toman": str(pl.price_toman) if pl.price_toman is not None else None,
                        "hourly_price_toman": str(pl.hourly_price_toman) if pl.hourly_price_toman is not None else None,
                        "min_balance_hours": pl.min_balance_hours,
                        "label": plan_label(pl),
                    })
            out.append({"id": p.id, "slug": p.slug, "title_fa": p.title_fa,
                        "version": CATALOG[p.slug][1], "desc_fa": p.desc_fa, "plans": plans})
        return out


class TopupRequest(BaseModel):
    amount_toman: str


@app.post("/api/topups/manual")
async def create_topup(req: TopupRequest, user: User = Depends(current_user)) -> dict:
    require_terms(user)
    try:
        amount = Decimal(req.amount_toman)
        async with SessionFactory() as session, session.begin():
            payment = await pay_svc.create_manual_topup(session, user.id, amount)
            pid = payment.id
            card = await get_setting(session, "manual_card_number", S.manual_card_number)
    except (InvalidOperation, ValueError):
        raise HTTPException(400, "invalid amount")
    return {"payment_id": pid, "amount_toman": str(amount),
            "card_number": card, "status": "pending"}


@app.post("/api/topups/{payment_id}/receipt")
async def upload_receipt(payment_id: int, file: UploadFile = File(...),
                         user: User = Depends(current_user)) -> dict:
    require_terms(user)
    limit = 5 * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, "receipt exceeds 5 MiB")
    if data.startswith(b"\xff\xd8\xff"):
        ext = "jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    else:
        raise HTTPException(415, "expected JPEG or PNG")
    stored = RECEIPT_DIR / f"payment-{payment_id}-{uuid.uuid4().hex}.{ext}"
    try:
        async with SessionFactory() as session, session.begin():
            payment = await pay_svc.mark_awaiting_approval(session, payment_id, str(stored), user.id)
            amount = Decimal(payment.amount_toman)
            await asyncio.to_thread(RECEIPT_DIR.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(stored.write_bytes, data)
    except pay_svc.InvalidPaymentState:
        raise HTTPException(409, "payment unavailable")
    except Exception:
        await asyncio.to_thread(stored.unlink, missing_ok=True)
        raise
    await _notify_owners_receipt(payment_id, user.id, amount, data, stored.name, f"image/{ext}")
    return {"ok": True, "status": "awaiting_approval"}


class PurchaseRequest(BaseModel):
    product_id: int
    plan_id: int
    bot_token: str
    admin_telegram_id: int
    quoted_price: Decimal | None = None


@app.post("/api/instances")
async def purchase(req: PurchaseRequest, user: User = Depends(current_user)) -> dict:
    require_terms(user)
    token = req.bot_token.strip()
    if token == S.telegram_bot_token or not TOKEN_RE.match(token):
        raise HTTPException(status_code=400, detail="invalid bot token format")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(f"https://api.telegram.org/bot{token}/getMe")
            me_data = resp.json()
    except Exception:
        raise HTTPException(status_code=502, detail="telegram unreachable")
    if resp.status_code != 200 or not me_data.get("ok"):
        raise HTTPException(status_code=400, detail="bot token rejected by telegram")
    bot_username = (me_data.get("result") or {}).get("username")
    if not bot_username:
        raise HTTPException(status_code=400, detail="bot has no username")

    if not await readiness.can_sell():
        raise HTTPException(503, "نصب موقتاً در دسترس نیست. مبلغی از کیف پول کسر نشد.")
    async with SessionFactory() as session, session.begin():
        product = (await session.execute(select(Product).where(Product.id == req.product_id))).scalar_one_or_none()
        plan = (await session.execute(select(Plan).where(Plan.id == req.plan_id))).scalar_one_or_none()
        if product is None or plan is None or plan.product_id != product.id:
            raise HTTPException(status_code=400, detail="invalid product/plan")
        if req.quoted_price is not None and req.quoted_price != inst_svc.display_price(plan):
            raise HTTPException(409, "قیمت تغییر کرده است. فهرست را دوباره باز کن.")
        try:
            inst = await inst_svc.create_purchase(
                session, user_id=user.id, product_id=product.id, plan=plan,
                bot_token=token, bot_username=bot_username,
                admin_telegram_id=req.admin_telegram_id,
                idempotency_key=f"buy:{user.id}:{uuid.uuid4().hex}",
            )
        except inst_svc.InvalidOrder as exc:
            raise HTTPException(400, str(exc))
        except inst_svc.DuplicateToken:
            raise HTTPException(status_code=409, detail="token already registered")
        except wallet_svc.InsufficientFunds:
            raise HTTPException(status_code=402, detail="insufficient balance")
        payload = provisioning.payload(inst, plan)
        inst_id = inst.id
    asyncio.create_task(provisioning.install(SessionFactory, provisioner, inst_id, payload))
    return {"instance_id": inst_id, "status": "provisioning", "bot_username": bot_username}


@app.get("/api/instances")
async def my_instances(user: User = Depends(current_user)) -> list:
    require_terms(user)
    async with SessionFactory() as session:
        mine = (await session.execute(
            select(Instance).where(Instance.user_id == user.id, Instance.status != "deleted")
            .order_by(Instance.created_at.desc())
        )).scalars().all()
        out = []
        for inst in mine:
            plan = (await session.execute(select(Plan).where(Plan.id == inst.plan_id))).scalar_one_or_none()
            out.append(instance_view(inst, plan))
        return out


async def _owned_instance(session, instance_id: int, user_id: int) -> Instance:
    inst = (await session.execute(select(Instance).where(Instance.id == instance_id))).scalar_one_or_none()
    if inst is None or inst.user_id != user_id or inst.status == "deleted":
        raise HTTPException(status_code=404, detail="instance not found")
    return inst


@app.get("/api/instances/{instance_id}/status")
async def instance_status(instance_id: int, user: User = Depends(current_user)) -> dict:
    require_terms(user)
    async with SessionFactory() as session:
        inst = await _owned_instance(session, instance_id, user.id)
    try:
        return {"runtime": await inst_svc.runtime_status(inst, provisioner)}
    except ProvisionerError as exc:
        raise HTTPException(502, "وضعیت فعلی در دسترس نیست.") from exc


@app.get("/api/instances/{instance_id}")
async def get_instance(instance_id: int, user: User = Depends(current_user)) -> dict:
    require_terms(user)
    async with SessionFactory() as session:
        inst = await _owned_instance(session, instance_id, user.id)
        plan = (await session.execute(select(Plan).where(Plan.id == inst.plan_id))).scalar_one_or_none()
        return instance_view(inst, plan)


@app.post("/api/instances/{instance_id}/{action}")
async def instance_action(instance_id: int, action: str, user: User = Depends(current_user)) -> dict:
    require_terms(user)
    if action not in ("stop", "start", "restart"):
        raise HTTPException(status_code=400, detail="unknown action")
    return await _manage(instance_id, user.id, action)


async def _manage(instance_id, uid, action, confirmation=""):
    try:
        async with SessionFactory() as session, session.begin():
            status = await inst_svc.manage(session, provisioner, instance_id, uid, action, confirmation)
        return {"ok": True, "status": status}
    except inst_svc.InvalidOrder as exc:
        raise HTTPException(409, str(exc))
    except ProvisionerError as exc:
        raise HTTPException(502, str(exc) if action == "delete" else "operation failed") from exc


class DeleteRequest(BaseModel):
    confirm_username: str


@app.delete("/api/instances/{instance_id}")
async def delete_instance(instance_id: int, req: DeleteRequest, user: User = Depends(current_user)) -> dict:
    require_terms(user)
    return await _manage(instance_id, user.id, "delete", req.confirm_username)


app.mount("/fonts", StaticFiles(directory=STATIC_DIR / "fonts"), name="fonts")


@app.get("/{full_path:path}")
def spa(full_path: str):
    if full_path.startswith("u-"):
        raise HTTPException(404, "instance unavailable")
    return FileResponse(STATIC_DIR / "index.html")
