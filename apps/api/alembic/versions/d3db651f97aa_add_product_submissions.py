"""Record completed web Add submissions.

Revision ID: d3db651f97aa
Revises: 6dc8332aad90
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3db651f97aa"
down_revision: str | Sequence[str] | None = "6dc8332aad90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table used to recognize completed submissions."""
    op.create_table(
        "product_submission",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column(
            "product_id",
            sa.Integer(),
            sa.ForeignKey("product.id", ondelete="SET NULL"),
            unique=True,
        ),
    )


def downgrade() -> None:
    """Remove submission records without changing inventory."""
    op.drop_table("product_submission")
