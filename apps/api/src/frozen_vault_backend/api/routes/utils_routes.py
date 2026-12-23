"""Endpoints for utility functions."""

from fastapi import APIRouter, Request

from frozen_vault_backend.api.dependencies.product_dependencies import SessionDependency
from frozen_vault_backend.api.deployment_info import DeploymentInfo, get_deployment_info
from frozen_vault_backend.orm.crud.product_location_crud import product_location_crud
from frozen_vault_backend.orm.crud.product_type_crud import product_type_crud
from frozen_vault_backend.orm.schemas.product_location_schemas import ProductLocationReadList
from frozen_vault_backend.orm.schemas.product_type_schemas import ProductTypeReadList

utils_router = APIRouter(prefix="/utils", tags=["Utilities"])


@utils_router.get("/deployment")
def get_deployment(request: Request) -> DeploymentInfo:
    """Get public deployment and runtime metadata."""
    return get_deployment_info(request)


@utils_router.get("/product_type_list")
async def get_product_type_list(*, session: SessionDependency) -> ProductTypeReadList:
    """Get all product types."""
    return ProductTypeReadList.from_db_product_type_list(
        product_type_list=product_type_crud.get_all(session)
    )


@utils_router.get("/product_location_list")
async def get_product_location_list(*, session: SessionDependency) -> ProductLocationReadList:
    """Get all product locations."""
    return ProductLocationReadList.from_db_product_location_list(
        product_location_list=product_location_crud.get_all(session)
    )
