"""One first-touch attribution policy for chat and Mini App."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db.models import Referral, User
from app.services import readiness


async def ensure(session, uid, username, ref_by=None, *, first_name=None):
    user = await session.get(User, uid)
    if user is None:
        valid_ref = None
        if ref_by:
            match = (
                User.invite_code == ref_by
                if isinstance(ref_by, str)
                else User.id == ref_by
            )
            valid_ref = await session.scalar(
                select(User.id).where(match, User.id != uid, User.is_banned.is_(False))
            )
        user = await session.scalar(
            insert(User)
            .values(id=uid, username=username, first_name=first_name, ref_by=valid_ref)
            .on_conflict_do_nothing(index_elements=[User.id])
            .returning(User)
        )
        if user is None:
            user = await session.get(User, uid)
        elif valid_ref:
            session.add(Referral(referrer_id=valid_ref, referred_id=uid))
    elif username and user.username != username:
        user.username = username
    return user


async def accept_terms(sessions, uid):
    async with sessions.begin() as session:
        user = await session.get(User, uid, with_for_update=True)
        if user.terms_accepted_at is not None:
            return
        user.terms_accepted_at = datetime.now(UTC)
        inviter = user.ref_by and await session.scalar(
            select(User.id).where(User.id == user.ref_by, User.is_banned.is_(False))
        )
    if inviter:
        await readiness.notify(
            "🎉 دعوت موفق\nیکی از دوستانت با لینک دعوت تو وارد شد و قوانین را پذیرفت.",
            recipient=inviter,
        )
