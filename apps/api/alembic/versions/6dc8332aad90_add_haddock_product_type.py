"""Add Haddock as a detailed fish type.

Revision ID: 6dc8332aad90
Revises: 14f7513a2c8d
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6dc8332aad90"
down_revision: str | Sequence[str] | None = "14f7513a2c8d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

HADDOCK = "haddock 🐟"
FISH = "fish 🐟"
PRODUCT_TYPE = sa.table("product_type", sa.column("id", sa.Integer), sa.column("name", sa.String))


def upgrade() -> None:
    """Seed Haddock on databases where it is missing."""
    connection = op.get_bind()
    if (
        connection.scalar(sa.select(PRODUCT_TYPE.c.id).where(PRODUCT_TYPE.c.name == HADDOCK))
        is None
    ):
        connection.execute(sa.insert(PRODUCT_TYPE).values(name=HADDOCK))


def downgrade() -> None:
    """Preserve products by reclassifying Haddock as Fish."""
    product = sa.table("product", sa.column("product_type_id", sa.Integer))
    connection = op.get_bind()
    haddock_id = connection.scalar(
        sa.select(PRODUCT_TYPE.c.id).where(PRODUCT_TYPE.c.name == HADDOCK)
    )
    if haddock_id is None:
        return
    fish_id = connection.scalar(sa.select(PRODUCT_TYPE.c.id).where(PRODUCT_TYPE.c.name == FISH))
    connection.execute(
        sa.update(product)
        .where(product.c.product_type_id == haddock_id)
        .values(product_type_id=fish_id)
    )
    connection.execute(sa.delete(PRODUCT_TYPE).where(PRODUCT_TYPE.c.id == haddock_id))
