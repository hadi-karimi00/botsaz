"""Seed + lookup for product/plans/node/settings. Prices live in DB (spec §6/§7);
these seeds are the spec's example numbers, editable via DB/admin later."""

from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.resources import BASE_CPU, BASE_MEMORY, BASE_PIDS
from app.db.models import Node, Plan, Product, Setting

DEFAULT_SETTINGS = {
    "preset": "199000",
    "referral_percent": "10",  # % commission on real purchases
    "grace_days": "7",  # monthly grace after expiry
    "topup_min_toman": "10000",
    "topup_max_toman": "50000000",
    "manual_card_number": "",  # shown for manual top-ups (else env)
}

MONTHLY = [(1, 199000), (3, 567000), (6, 1075000), (12, 1990000)]
CATALOG = {
    "faoxima": (
        "فاکسیما",
        (Path(__file__).resolve().parents[2] / "products/faoxima/src/version").read_text().strip(),
        "فروش و تمدید اشتراک با مینی‌اپ فارسی، پنل مدیریت و گزارش فروش. مناسب پنل‌های مرزبان، 3x-ui و Remnawave.",
    ),
    "mirza": (
        "سرویس‌یار",
        "0.9.5",
        "مدیریت سرویس، سفارش و نمایندگی با مینی‌اپ، گزارش مالی و یادآوری انقضا. سازگار با مرزبان، هیدیفای و میکروتیک. نسخهٔ تغییر‌یافته از ربات میرزا (MirzaBot).",
    ),
    "pasargad": (
        "پنل‌ساز پاسارگاد",
        "b0c20e6",
        "فروش و شارژ پنل نمایندگی PasarGuard API v5، مدیریت سفارش‌ها، کیف پول، تیکت و مینی‌اپ. برای فروش، پنل و کلید API خودتان را از بخش مدیریت تنظیم کنید.",
    ),
}


async def seed_if_empty(session: AsyncSession) -> None:
    settings = get_settings()
    for slug, (title, version, desc) in CATALOG.items():
        product = await session.scalar(select(Product).where(Product.slug == slug))
        new = product is None
        if new:
            product = Product(
                slug=slug,
                is_active=slug == "faoxima" or settings.instance_mode == "webhook",
            )
            session.add(product)
        product.title_fa = title
        product.desc_fa = desc
        product.image = {
            "faoxima": settings.product_image,
            "mirza": settings.mirza_image,
            "pasargad": settings.pasargad_image,
        }[slug]
        await session.flush()
        if not new:
            # Only replace the previous factory defaults for future purchases.
            await session.execute(
                update(Plan)
                .where(
                    Plan.product_id == product.id,
                    Plan.cpu_limit == 1,
                    Plan.mem_limit_mb == 512,
                    Plan.pids_limit == 256,
                )
                .values(
                    cpu_limit=BASE_CPU, mem_limit_mb=BASE_MEMORY, pids_limit=BASE_PIDS
                )
            )
            continue
        for i, (months, price) in enumerate(MONTHLY):
            session.add(
                Plan(
                    product_id=product.id,
                    kind="monthly",
                    months=months,
                    price_toman=price,
                    sort_order=i,
                )
            )
        session.add(
            Plan(
                product_id=product.id,
                kind="hourly",
                hourly_price_toman=300,
                min_balance_hours=48,
                sort_order=10,
            )
        )
        session.add(
            Plan(product_id=product.id, kind="trial", trial_hours=6, sort_order=20)
        )

    if (
        await session.execute(select(Node).where(Node.name == "local"))
    ).scalar_one_or_none() is None:
        session.add(
            Node(
                name="local",
                docker_host="tcp://docker-socket-proxy:2375",
                max_instances=100,
            )
        )

    for key, value in DEFAULT_SETTINGS.items():
        if (
            await session.execute(select(Setting).where(Setting.key == key))
        ).scalar_one_or_none() is None:
            session.add(Setting(key=key, value=value))
    await session.commit()


async def get_setting(session: AsyncSession, key: str, default: str = "") -> str:
    row = (
        await session.execute(select(Setting).where(Setting.key == key))
    ).scalar_one_or_none()
    if row is not None and row.value != "":
        return row.value
    return default


async def list_plans(session: AsyncSession, product_id: int, kind: str) -> list[Plan]:
    stmt = (
        select(Plan)
        .where(
            Plan.product_id == product_id, Plan.kind == kind, Plan.is_active.is_(True)
        )
        .order_by(Plan.sort_order)
    )
    return list((await session.execute(stmt)).scalars().all())


async def main():
    from app.db.session import SessionFactory, engine

    async with SessionFactory() as session:
        await seed_if_empty(session)
    await engine.dispose()


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
