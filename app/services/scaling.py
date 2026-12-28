"""One-step live upgrades. Caller locks the instance until the audit entry commits."""

from datetime import UTC, datetime

from app.core.resources import AUTO_MAX, next_tier
from app.db.models import AuditLog, Product
from app.services.instances import InvalidOrder


def describe(info):
    return f"{info['memory']} MiB • {info['cpu']:g} CPU"


def pressure(previous, current):
    """Require consecutive samples from the same boot, quota and 2-minute schedule."""
    if not previous or not current["isolated"] or not previous["isolated"]:
        return None
    if any(current[k] != previous[k] for k in ("started", "cpu", "memory")):
        return None
    elapsed = current["at"] - previous["at"]
    delta = current["cpu_ns"] - previous["cpu_ns"]
    if not 60 <= elapsed <= 180 or delta < 0:
        return None
    cpu = delta / 1e9 / elapsed / current["cpu"]
    memory = current["used"] / current["memory"]
    if cpu >= 0.8 or memory >= 0.8:
        return f"پردازنده {cpu:.0%} • حافظه {memory:.0%}"
    return None


async def upgrade(session, client, inst, info, target, actor=None, reason=""):
    tier = next_tier(info)
    if (
        inst.status not in ("running", "stopped")
        or not tier
        or tier[0] != target
        or info.get("stopped", False) != (inst.status == "stopped")
    ):
        raise InvalidOrder("وضعیت یا سطح منابع تغییر کرده است. دوباره بررسی کن.")
    now = datetime.now(UTC)
    if actor is None and (
        inst.status != "running"
        or not inst.meta.get("autoscale", True)
        or target > AUTO_MAX
        or now.timestamp() - inst.meta.get("scaled_at", 0) < 1800
    ):
        return None
    product = await session.get(Product, inst.product_id)
    result = await client.increase(inst.domain, target)
    if result.get("blocked"):
        raise InvalidOrder("حافظهٔ آزاد سرور برای ارتقای امن کافی نیست.")
    before, after = result["before"], result["after"]
    inst.meta = {**inst.meta, "scaled_at": now.timestamp(), "resources": after}
    session.add(
        AuditLog(
            actor_id=actor,
            action="instance.scale",
            target=inst.domain,
            meta={
                **result,
                "used_mb": info["used"],
                "reason": reason,
                "instance_id": inst.id,
                "owner": inst.user_id,
            },
        )
    )
    mode = f"دستی توسط مدیر {actor}" if actor else "خودکار • سه بازهٔ پیاپی"
    usage = (
        f"مصرف حافظه: {info['used']} MiB • پردازش‌ها: {info['processes']} از {after['pids']}"
        if info["isolated"]
        else "ربات خاموش است."
        if info.get("stopped")
        else "مصرف مستقل قابل اندازه‌گیری نیست."
    )
    return (
        f"✅ ارتقای منابع • {mode}\nربات: @{inst.bot_username} • سفارش #{inst.id}\n"
        f"محصول: {product.title_fa}\nمالک: {inst.user_id} • مسیر: /{inst.domain}\n"
        f"قبل: {describe(before)}\nبعد: {describe(after)}\n"
        f"افزایش: {after['memory'] - before['memory']} MiB حافظه و {after['cpu'] - before['cpu']:g} هسته\n"
        f"{usage}\n"
        f"{reason or 'درخواست مدیر'}\nزمان: {now:%Y-%m-%d %H:%M} UTC\n"
        "هزینه و مدت اشتراک تغییر نکرد."
    )
