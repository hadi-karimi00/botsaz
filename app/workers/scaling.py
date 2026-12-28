"""Sample separately from billing so a slow Docker node cannot delay charges."""

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.resources import AUTO_MAX, next_tier
from app.db.models import Instance
from app.db.session import SessionFactory
from app.provisioner.client import ProvisionerClient, ProvisionerError
from app.services import readiness, scaling
from app.services.instances import InvalidOrder

log = logging.getLogger(__name__)
client = ProvisionerClient()
history = {}


async def check(iid, domain):
    try:
        info = await client.resources(domain)
        if info.get("stopped"):
            history.pop(iid, None)
            return
        previous, readings = history.get(iid, (None, []))
        reading = scaling.pressure(previous, info)
        readings = readings + [reading] if reading else []
        history[iid] = info, readings
        if not info["isolated"]:
            log.warning("Instance %s lacks isolated memory statistics", iid)
            return
        if len(readings) < 3:
            return
        history.pop(iid)
        tier = next_tier(info)
        async with SessionFactory.begin() as s:
            inst = await s.get(Instance, iid, with_for_update=True)
            now = datetime.now(UTC).timestamp()
            if (
                not inst
                or inst.status != "running"
                or inst.domain != domain
                or not inst.meta.get("autoscale", True)
                or now - inst.meta.get("scaled_at", 0) < 1800
                or now - inst.meta.get("scale_alert", 0) < 1800
            ):
                return
            reason = "\n".join(readings)
            try:
                if not tier or tier[0] > AUTO_MAX:
                    raise InvalidOrder("سقف ارتقای خودکار رسیده است.")
                message = await scaling.upgrade(
                    s, client, inst, info, tier[0], reason=reason
                )
            except (InvalidOrder, ProvisionerError) as exc:
                problem = (
                    str(exc)
                    if isinstance(exc, InvalidOrder)
                    else "تغییر منابع در Docker تأیید نشد."
                )
                message = (
                    f"⚠️ @{inst.bot_username} • سفارش #{iid} • مالک {inst.user_id}\n"
                    f"{problem}\nسطح فعلی: {scaling.describe(info)}\n{reason}"
                )
                inst.meta = {**inst.meta, "scale_alert": now}
        if message:
            await readiness.notify(message)
    except Exception as exc:  # noqa: BLE001 - isolate a failed tenant from the rest of the batch
        history.pop(iid, None)
        log.warning("Resource sampling failed for %s: %s", iid, type(exc).__name__)


async def resource_tick(ctx):
    async with SessionFactory() as s:
        rows = (
            await s.execute(
                select(Instance.id, Instance.domain).where(
                    Instance.status == "running",
                    Instance.meta["autoscale"].as_boolean().is_not(False),
                )
            )
        ).all()
    for iid in history.keys() - {row.id for row in rows}:
        history.pop(iid)
    for start in range(0, len(rows), 6):
        await asyncio.gather(*(check(*row) for row in rows[start : start + 6]))
