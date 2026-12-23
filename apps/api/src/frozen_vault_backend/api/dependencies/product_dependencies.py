"""Dependencies for product routes."""

from collections.abc import AsyncGenerator, Generator
from contextlib import nullcontext
from typing import Annotated

from fastapi import Body, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.status import HTTP_404_NOT_FOUND

from frozen_vault_backend.config import config
from frozen_vault_backend.orm.crud.product_crud import product_crud
from frozen_vault_backend.orm.database import get_session
from frozen_vault_backend.orm.models.db_models import Product
from frozen_vault_backend.orm.schemas.product_schemas import ProductUpdate


async def _guard_in_memory_session(request: Request) -> AsyncGenerator[None]:
    """Keep transactions from overlapping on in-memory SQLite's shared connection."""
    guard = (
        request.app.state.in_memory_session_lock if config.db_type == "in_memory" else nullcontext()
    )
    async with guard:
        yield


def _request_session(_: Annotated[None, Depends(_guard_in_memory_session)]) -> Generator[Session]:
    """Keep the connection guard held until the session closes."""
    yield from get_session()


SessionDependency = Annotated[Session, Depends(_request_session)]


def get_db_product(product_id: int, session: SessionDependency) -> Product:
    """Get a product from the database."""
    product = product_crud.get(session=session, row_id=product_id)
    if product is None:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND, detail="Product not found in the database."
        )
    return product


def get_validated_product_for_update(
    product_id: int, product_update: Annotated[ProductUpdate, Body()], session: SessionDependency
) -> tuple[Product, ProductUpdate]:
    """Get a product and validate the update data against it."""
    product = product_crud.get(session=session, row_id=product_id)
    if product is None:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND, detail="Product not found in the database."
        )

    # Validate update data against existing product
    product_update.validate_against_existing_product(product)

    return product, product_update


ProductDependency = Annotated[Product, Depends(get_db_product)]
ValidatedProductUpdateDependency = Annotated[
    tuple[Product, ProductUpdate], Depends(get_validated_product_for_update)
]
