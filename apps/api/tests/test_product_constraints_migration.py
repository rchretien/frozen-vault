"""Tests for the inventory unit and expiry migration."""

from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory


def test_upgrade_keeps_existing_products_and_accepts_pieces_with_past_expiry() -> None:
    """Upgrade an existing database through the Alembic revision chain."""
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "alembic"))
    previous_head = "8f4c2d9a1b6e"
    engine = sa.create_engine("sqlite://")

    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        for revision in reversed(list(scripts.iterate_revisions(previous_head, "base"))):
            revision.module.upgrade()

        insert = sa.text(
            "INSERT INTO product "
            "(name, description, quantity, unit, creation_date, expiry_date, "
            "product_type_id, product_location_id) "
            "VALUES (:name, '', 1, :unit, '2026-07-01', :expiry, 1, 1)"
        )
        connection.execute(insert, {"name": "Stock", "unit": "boxes", "expiry": "2026-08-01"})

        for revision in reversed(list(scripts.iterate_revisions("head", previous_head))):
            revision.module.upgrade()

        connection.execute(insert, {"name": "Soup", "unit": "pieces", "expiry": "2026-06-01"})
        products = connection.execute(sa.text("SELECT name, unit FROM product ORDER BY id"))
        assert products.all() == [("Stock", "boxes"), ("Soup", "pieces")]
