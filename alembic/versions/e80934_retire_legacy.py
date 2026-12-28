"""Remove the previous catalog entry, preserving any past order history."""
import sqlalchemy as sa
from alembic import op

revision = "e80934"
down_revision = "d762a19"


def upgrade():
    db = op.get_bind()
    old = db.scalar(sa.text("SELECT id FROM products WHERE slug='pasargad' FOR UPDATE"))
    if old is None:
        return
    params = {"product": old}
    if db.scalar(sa.text("""
        SELECT EXISTS(SELECT FROM instances WHERE product_id=:product
                      AND status NOT IN ('failed','deleted'))
    """), params):
        raise RuntimeError("A previous panel builder is still deployed. Back it up before retiring it.")
    db.execute(sa.text("""
        DELETE FROM plans WHERE product_id=:product
        AND NOT EXISTS (SELECT FROM instances WHERE plan_id=plans.id)
    """), params)
    # Only referenced, inactive records can remain. Never transfer a prior order to a new product.
    db.execute(sa.text("UPDATE plans SET is_active=false WHERE product_id=:product"), params)
    db.execute(sa.text("UPDATE products SET is_active=false WHERE id=:product"), params)
    db.execute(sa.text("""
        DELETE FROM products WHERE id=:product
        AND NOT EXISTS (SELECT FROM instances WHERE product_id=:product)
    """), params)


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to recover the previous catalog")
