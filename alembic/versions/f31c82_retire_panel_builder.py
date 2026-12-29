"""Remove unused panel-builder plans and keep any referenced order history."""
import sqlalchemy as sa
from alembic import op

revision = "f31c82"
down_revision = "e80934"


def upgrade():
    db = op.get_bind()
    product = db.scalar(sa.text("SELECT id FROM products WHERE slug='simorgh' FOR UPDATE"))
    if product is None:
        return
    params = {"pid": product}
    db.execute(sa.text("UPDATE products SET is_active=false WHERE id=:pid"), params)
    db.execute(sa.text("UPDATE plans SET is_active=false WHERE product_id=:pid"), params)
    db.execute(sa.text("""
        DELETE FROM plans WHERE product_id=:pid
        AND NOT EXISTS (SELECT FROM instances WHERE plan_id=plans.id)
    """), params)
    db.execute(sa.text("""
        DELETE FROM products WHERE id=:pid
        AND NOT EXISTS (SELECT FROM instances WHERE product_id=:pid)
    """), params)


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to recover deleted plans")
