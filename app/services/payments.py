"""Payments: manual gateway now (card-to-card with receipt + admin approval).
NowPayments/Plisio plug into the same shape in M6 (create -> pending ->
gateway webhook/poll -> confirmed -> wallet credit with idempotency key)."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog, Payment
from app.services import wallet
from app.services.pricing import get_setting


class InvalidPaymentState(Exception):
    pass


async def create_manual_topup(session: AsyncSession, user_id: int, amount: Decimal) -> Payment:
    lo = Decimal(await get_setting(session, "topup_min_toman", "10000"))
    hi = Decimal(await get_setting(session, "topup_max_toman", "50000000"))
    if not amount.is_finite() or not 0 < lo <= amount <= hi or amount != amount.quantize(Decimal("1")):
        raise ValueError(f"invalid amount ({lo}–{hi})")
    payment = Payment(user_id=user_id, gateway="manual", amount_toman=amount, status="pending", raw_payload={})
    session.add(payment)
    await session.flush()
    session.add(AuditLog(actor_id=user_id, action="payment.created", target=str(payment.id),
                         meta={"amount": str(amount), "gateway": "manual"}))
    await session.flush()
    return payment


async def mark_awaiting_approval(session: AsyncSession, payment_id: int, receipt_file_id: str, user_id: int) -> Payment:
    payment = await session.scalar(select(Payment).where(
        Payment.id == payment_id, Payment.user_id == user_id, Payment.gateway == "manual"
    ).with_for_update())
    if payment is None or payment.status != "pending":
        raise InvalidPaymentState("manual payment unavailable")
    payment.status = "awaiting_approval"
    payment.raw_payload = {**(payment.raw_payload or {}), "receipt_file_id": receipt_file_id}
    await session.flush()
    return payment


async def approve_manual(session: AsyncSession, payment_id: int, actor_id: int) -> Payment:
    payment = (await session.execute(
        select(Payment).where(Payment.id == payment_id, Payment.gateway == "manual").with_for_update()
    )).scalar_one()
    if payment.status == "confirmed":
        return payment  # idempotent re-approve
    if payment.status != "awaiting_approval":
        raise InvalidPaymentState(f"payment {payment_id} is {payment.status}")
    await wallet.credit(session, payment.user_id, Decimal(payment.amount_toman), "topup",
                        f"topup:{payment.id}", ref=str(payment.id), meta={"gateway": "manual"})
    payment.status = "confirmed"
    session.add(AuditLog(actor_id=actor_id, action="payment.approved", target=str(payment.id),
                         meta={"user_id": payment.user_id, "amount": str(payment.amount_toman)}))
    await session.flush()
    return payment


async def reject_manual(session: AsyncSession, payment_id: int, actor_id: int) -> Payment:
    payment = (await session.execute(
        select(Payment).where(Payment.id == payment_id, Payment.gateway == "manual").with_for_update()
    )).scalar_one()
    if payment.status == "rejected":
        return payment
    if payment.status != "awaiting_approval":
        raise InvalidPaymentState(f"payment {payment_id} is {payment.status}")
    payment.status = "rejected"
    session.add(AuditLog(actor_id=actor_id, action="payment.rejected", target=str(payment.id), meta={}))
    await session.flush()
    return payment
