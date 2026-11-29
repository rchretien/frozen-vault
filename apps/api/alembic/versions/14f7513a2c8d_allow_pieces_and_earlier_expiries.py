"""Allow pieces and earlier vendor expiry dates.

Revision ID: 14f7513a2c8d
Revises: 8f4c2d9a1b6e
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "14f7513a2c8d"
down_revision: str | Sequence[str] | None = "8f4c2d9a1b6e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite batch reflection omits the existing unnamed quantity check.
PRODUCT_CHECKS = (sa.CheckConstraint("quantity >= 1"),)


def upgrade() -> None:
    """Expand allowed units and let the web form handle earlier expiries."""
    with op.batch_alter_table("product", table_args=PRODUCT_CHECKS) as batch:
        batch.drop_constraint("unit_check", type_="check")
        batch.create_check_constraint("unit_check", "unit IN ('g', 'boxes', 'bottles', 'pieces')")
        batch.drop_constraint("expiry_date_check", type_="check")


def downgrade() -> None:
    """Restore the old checks if existing rows satisfy them."""
    with op.batch_alter_table("product", table_args=PRODUCT_CHECKS) as batch:
        batch.drop_constraint("unit_check", type_="check")
        batch.create_check_constraint("unit_check", "unit IN ('g', 'boxes', 'bottles')")
        batch.create_check_constraint("expiry_date_check", "expiry_date > creation_date")
