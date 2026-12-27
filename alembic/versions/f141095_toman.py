"""Switch an unused store to toman. Never reinterpret real balances as a new currency."""

from alembic import op
from sqlalchemy import text

revision = "f141095"
down_revision = "5d320b949e7e"


def upgrade():
    from app.db.models import Campaign

    Campaign.__table__.create(op.get_bind())
    if op.get_bind().scalar(
        text("""
        SELECT EXISTS (SELECT FROM users WHERE balance_usd <> 0)
            OR EXISTS (SELECT FROM transactions WHERE amount_usd <> 0)
            OR EXISTS (SELECT FROM payments WHERE status IN ('pending','awaiting_approval','confirmed'))
            OR EXISTS (SELECT FROM instances WHERE status NOT IN ('failed','deleted'))
    """)
    ):
        raise RuntimeError(
            "Legacy balances, payments or subscriptions require a separate currency migration"
        )
    for table, field in (
        ("users", "balance"),
        ("plans", "price"),
        ("plans", "hourly_price"),
        ("payments", "amount"),
        ("transactions", "amount"),
    ):
        op.alter_column(table, field + "_usd", new_column_name=field + "_toman")
    op.execute("""UPDATE plans SET price_toman=CASE months WHEN 1 THEN 199000
        WHEN 3 THEN 567000 WHEN 6 THEN 1075000 WHEN 12 THEN 1990000 END WHERE kind='monthly'""")
    op.execute("UPDATE plans SET hourly_price_toman=300 WHERE kind='hourly'")


def downgrade():
    raise RuntimeError(
        "Restore the pre-upgrade backup to return to the previous currency"
    )
