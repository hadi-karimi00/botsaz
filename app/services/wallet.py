"""Wallet ledger: every balance change is one DB transaction with a row lock
(SELECT ... FOR UPDATE) and a unique idempotency_key. Balance column must
always equal SUM(transactions.amount_toman) — a daily audit job verifies it (M7+)."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Transaction, User


class InsufficientFunds(Exception):
    pass


async def _apply(session: AsyncSession, user_id: int, signed_amount: Decimal, tx_type: str,
                 idempotency_key: str, ref: str | None, meta: dict | None) -> Transaction:
    user = await session.get(User, user_id, with_for_update=True, populate_existing=True)
    existing = await session.scalar(select(Transaction).where(Transaction.idempotency_key == idempotency_key))
    if existing is not None:
        if (existing.user_id, existing.amount_toman, existing.type, existing.ref) != (user_id, signed_amount, tx_type, ref):
            raise ValueError("conflicting wallet idempotency key")
        return existing

    new_balance = Decimal(user.balance_toman) + signed_amount
    if new_balance < 0:
        raise InsufficientFunds(f"user {user_id} balance {user.balance_toman} < required {-signed_amount}")
    user.balance_toman = new_balance
    tx = Transaction(
        user_id=user_id,
        type=tx_type,
        amount_toman=signed_amount,
        balance_after=new_balance,
        idempotency_key=idempotency_key,
        ref=ref,
        meta=meta or {},
    )
    session.add(tx)
    await session.flush()
    return tx


async def credit(session: AsyncSession, user_id: int, amount: Decimal, tx_type: str,
                 idempotency_key: str, ref: str | None = None, meta: dict | None = None) -> Transaction:
    if amount <= 0:
        raise ValueError("credit amount must be positive")
    return await _apply(session, user_id, amount, tx_type, idempotency_key, ref, meta)


async def debit(session: AsyncSession, user_id: int, amount: Decimal, tx_type: str,
                 idempotency_key: str, ref: str | None = None, meta: dict | None = None) -> Transaction:
    if amount <= 0:
        raise ValueError("debit amount must be positive")
    return await _apply(session, user_id, -amount, tx_type, idempotency_key, ref, meta)


async def get_balance(session: AsyncSession, user_id: int) -> Decimal:
    user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
    return Decimal(user.balance_toman)
