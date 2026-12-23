"""Server-rendered inventory routes for the mobile web UI."""

import json
import logging
import re
from contextlib import suppress
from datetime import date, datetime
from hashlib import sha256
from typing import Annotated, Any, BinaryIO, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from google.genai.errors import APIError
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.orm.exc import StaleDataError
from starlette.status import (
    HTTP_200_OK,
    HTTP_303_SEE_OTHER,
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from frozen_vault_backend.api.dependencies.product_dependencies import SessionDependency
from frozen_vault_backend.api.deployment_info import get_deployment_info
from frozen_vault_backend.api.product_label import (
    PRODUCT_LABEL_MODEL,
    ProductLabelExtraction,
    extract_product_label,
)
from frozen_vault_backend.config import config
from frozen_vault_backend.exceptions import (
    InvalidExpiryDateError,
    InvalidProductLocationError,
    InvalidProductTypeError,
    ProductPhotoError,
)
from frozen_vault_backend.orm.constants import QUICK_QUANTITY_UNITS
from frozen_vault_backend.orm.crud.product_crud import product_crud
from frozen_vault_backend.orm.enums.base_enums import (
    OrderByEnum,
    ProductLocationEnum,
    ProductTypeEnum,
    ProductUnitEnum,
)
from frozen_vault_backend.orm.models.db_models import Product, ProductSubmission
from frozen_vault_backend.orm.schemas.product_schemas import (
    ProductCreate,
    ProductRead,
    ProductUpdate,
)
from frozen_vault_backend.product_photos import (
    MAX_PHOTO_BYTES,
    MAX_PHOTO_MB,
    PHOTO_BYTES_ERROR,
    product_photo_jpeg,
    product_photo_path,
)
from frozen_vault_backend.web.templating import expiry_status, format_date_display, templates

inventory_web_router = APIRouter(include_in_schema=False)
logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 10
LIMIT_STEP = 10
FORM_ERROR_FLASH = "Product could not be saved. Check the highlighted fields and try again."
DATE_INPUT_ERROR = "Enter a valid date in DD/MM/YYYY format."
LABEL_UNAVAILABLE = (
    "Label analysis is unavailable. You can keep the photo and enter the details manually."
)
SORT_OPTIONS = {
    "newest": (OrderByEnum.ID, False),
    "expiry": (OrderByEnum.EXPIRY_DATE, True),
    "name_asc": (OrderByEnum.NAME, True),
    "name_desc": (OrderByEnum.NAME, False),
}
FREEZER_ANALYTICS_SCOPES = {
    "all": ("all", "All locations"),
    "big-freezer": (ProductLocationEnum.BIG_FREEZER.value, "Big Freezer"),
    "small-freezer": (ProductLocationEnum.SMALL_FREEZER.value, "Small Freezer"),
    "refrigerator": (ProductLocationEnum.REFRIGERATOR.value, "Refrigerator"),
}


def _normalise_filters(
    *,
    q: str = "",
    product_type: str = "",
    product_location: str = "",
    expiry_from: str = "",
    expiry_to: str = "",
    urgency: str = "all",
    sort: str = "newest",
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Normalise UI filter values so templates can rely on stable state."""
    safe_sort = sort if sort in SORT_OPTIONS else "newest"
    safe_limit = max(LIMIT_STEP, limit)
    safe_urgency = urgency if urgency in {"all", "soon", "expired"} else "all"
    return {
        "q": q.strip(),
        "product_type": product_type.strip(),
        "product_location": product_location.strip(),
        "expiry_from": expiry_from.strip(),
        "expiry_to": expiry_to.strip(),
        "urgency": safe_urgency,
        "sort": safe_sort,
        "limit": safe_limit,
    }


def _list_query_params(filters: dict[str, Any], *, limit: int | None = None) -> dict[str, Any]:
    """Build query parameters for list refreshes and load-more actions."""
    return {
        "q": filters["q"],
        "product_type": filters["product_type"],
        "product_location": filters["product_location"],
        "expiry_from": filters["expiry_from"],
        "expiry_to": filters["expiry_to"],
        "urgency": filters["urgency"],
        "sort": filters["sort"],
        "limit": limit if limit is not None else filters["limit"],
    }


def _current_path_with_query(request: Request) -> str:
    """Return the current relative path plus query string for return navigation."""
    query_items = [
        (key, value)
        for key, value in request.query_params.multi_items()
        if key not in {"flash", "flash_level"}
    ]
    if query_items:
        return f"{request.url.path}?{urlencode(query_items)}"
    return request.url.path


def _safe_return_to(return_to: str | None, *, fallback: str = "/") -> str:
    """Keep return navigation inside the app to avoid open redirects."""
    if (
        return_to
        and return_to.startswith("/")
        and not return_to.startswith("//")
        and not re.search(r"[\x00-\x1f\\]", return_to)
    ):
        return return_to
    return fallback


def _with_query_params(base_url: str, **params: Any) -> str:
    """Append query parameters to a relative URL."""
    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}{urlencode(params)}"


def _url_path_for(request: Request, route_name: str, **path_params: Any) -> str:
    """Return a named route URL as a path-only value."""
    return request.url_for(route_name, **path_params).path


def _url_path_with_query(
    request: Request, route_name: str, *, query_params: dict[str, Any], **path_params: Any
) -> str:
    """Return a named route path with query parameters."""
    return _with_query_params(_url_path_for(request, route_name, **path_params), **query_params)


def _mutation_response(
    *, request: Request, return_to: str | None, message: str, show_confirmation: bool
) -> Response:
    """Confirm a completed write and return to the requested view."""
    safe_return_to = _safe_return_to(return_to, fallback=_url_path_for(request, "home_page"))
    destination = _with_query_params(safe_return_to, flash=message, flash_level="success")
    if show_confirmation:
        return templates.TemplateResponse(
            request=request,
            name="inventory/mutation_confirmation.html",
            context={"message": message, "destination": destination},
            headers={"Cache-Control": "no-store"},
        )
    return RedirectResponse(url=destination, status_code=HTTP_303_SEE_OTHER)


def _parse_filter_date(value: str) -> date | None:
    """Parse the same calendar date format used by the inventory controls."""
    with suppress(ValueError):
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    return None


def _photo_upload_context(request: Request) -> dict[str, str | int]:
    """Provide shared upload limits and the configured label analysis URL."""
    return {
        "max_photo_bytes": MAX_PHOTO_BYTES,
        "max_photo_mb": MAX_PHOTO_MB,
        "photo_size_error": PHOTO_BYTES_ERROR,
        "label_analysis_url": (
            _url_path_for(request, "analyze_product_label") if config.gemini_api_key else ""
        ),
    }


def _get_inventory_context(
    *,
    request: Request,
    session: SessionDependency,
    q: str,
    product_type: str,
    product_location: str,
    urgency: str,
    sort: str,
    limit: int,
    active_nav: str,
    expiry_from: str = "",
    expiry_to: str = "",
) -> dict[str, Any]:
    """Build the inventory page context shared by full-page and partial renders."""
    filters = _normalise_filters(
        q=q,
        product_type=product_type,
        product_location=product_location,
        expiry_from=expiry_from,
        expiry_to=expiry_to,
        urgency=urgency,
        sort=sort,
        limit=limit,
    )
    start = _parse_filter_date(filters["expiry_from"])
    end = _parse_filter_date(filters["expiry_to"])
    expiry_error = None
    if (filters["expiry_from"] and start is None) or (filters["expiry_to"] and end is None):
        expiry_error = "Enter a valid date."
    elif start is not None and end is not None and start > end:
        expiry_error = "The end date must be on or after the start date."

    order_by, ascending = SORT_OPTIONS[filters["sort"]]
    paginated_response = product_crud.get_multi_filtered_paginated(
        session=session,
        limit=filters["limit"],
        offset=0,
        name_query=filters["q"],
        product_type=filters["product_type"] or None,
        product_location=filters["product_location"] or None,
        expiry_from=start if expiry_error is None else None,
        expiry_to=end if expiry_error is None else None,
        urgency=None if filters["urgency"] == "all" else filters["urgency"],
        order_by=order_by,
        ascending=ascending,
    )
    products = [ProductRead.from_model(product) for product in paginated_response.data]
    grouped_products = {
        "expired": [
            product
            for product in products
            if expiry_status(product.best_quality_until) == "expired"
        ],
        "expiring-soon": [
            product
            for product in products
            if expiry_status(product.best_quality_until) == "expiring-soon"
        ],
        "fresh": [
            product for product in products if expiry_status(product.best_quality_until) == "fresh"
        ],
    }
    if filters["urgency"] == "expired":
        group_config = [("expired", "Expired now", "Products that need to be removed or replaced.")]
    elif filters["urgency"] == "soon":
        group_config = [
            ("expired", "Already expired", "Past the safe window and worth checking first."),
            (
                "expiring-soon",
                "Use soon",
                "Still safe, but should be prioritised in the next few days.",
            ),
        ]
    else:
        group_config = [
            ("expired", "Expired now", "Handle these first so they do not get lost in the list."),
            (
                "expiring-soon",
                "Use soon",
                "Build the next meals around these before they cross the line.",
            ),
            ("fresh", "Fresh later", "Everything else that can stay in storage a bit longer."),
        ]
    product_groups = [
        {
            "key": key,
            "title": title,
            "description": description,
            "products": grouped_products[key],
            "count": len(grouped_products[key]),
        }
        for key, title, description in group_config
        if grouped_products[key]
    ]
    has_more = paginated_response.total > filters["limit"]
    soon_count = product_crud.get_multi_filtered_paginated(
        session=session,
        limit=1,
        offset=0,
        urgency="soon",
        order_by=OrderByEnum.EXPIRY_DATE,
        ascending=True,
    ).total
    expired_count = product_crud.get_multi_filtered_paginated(
        session=session,
        limit=1,
        offset=0,
        urgency="expired",
        order_by=OrderByEnum.EXPIRY_DATE,
        ascending=True,
    ).total
    is_soon_view = active_nav == "soon"
    filter_action_url = _url_path_for(
        request, "inventory_soon" if is_soon_view else "inventory_home"
    )
    default_sort = "expiry" if is_soon_view else "newest"
    load_more_url = None
    if has_more:
        load_more_url = _with_query_params(
            filter_action_url, **_list_query_params(filters, limit=filters["limit"] + LIMIT_STEP)
        )

    current_url = _current_path_with_query(request)
    filter_params = _list_query_params(filters)
    all_params = {**filter_params, "urgency": "all"}
    soon_params = {**filter_params, "urgency": "soon"}
    expired_params = {**filter_params, "urgency": "expired"}
    all_url = _url_path_with_query(request, "inventory_home", query_params=all_params)
    soon_url = _url_path_with_query(request, "inventory_soon", query_params=soon_params)
    expired_url = _url_path_with_query(request, "inventory_soon", query_params=expired_params)

    has_filters = bool(
        filters["q"]
        or filters["product_type"]
        or filters["product_location"]
        or (expiry_error is None and (start is not None or end is not None))
    )
    page_headline = (
        "Clear the urgent queue." if is_soon_view else "Find, filter, and update items fast."
    )
    page_copy = (
        "Focus on expired products and items that should be used in the next few days."
        if is_soon_view
        else "Search by name, narrow by urgency, and keep every product easy to manage."
    )
    page_meta_description = (
        "Review FrozenVault products that are expired or expiring soon."
        if is_soon_view
        else "Search, filter, and manage your FrozenVault fridge inventory."
    )

    return {
        "request": request,
        **_photo_upload_context(request),
        "active_nav": active_nav,
        "products": products,
        "product_groups": product_groups,
        "filters": filters,
        "has_filters": has_filters,
        "can_reset_filters": (has_filters or bool(expiry_error) or filters["sort"] != default_sort),
        "expiry_error": expiry_error,
        "total": paginated_response.total,
        "soon_count": soon_count,
        "expired_count": expired_count,
        "has_more": has_more,
        "load_more_url": load_more_url,
        "current_url": current_url,
        "filter_urls": {"all": all_url, "soon": soon_url, "expired": expired_url},
        "filter_action_url": filter_action_url,
        "reset_url": (
            _with_query_params(filter_action_url, urgency="expired")
            if filters["urgency"] == "expired"
            else filter_action_url
        ),
        "default_sort": default_sort,
        "sort_options": [
            ("newest", "Newest first"),
            ("expiry", "Best-quality date (earliest first)"),
            ("name_asc", "Name A-Z"),
            ("name_desc", "Name Z-A"),
        ],
        "product_type_options": [enum.value for enum in ProductTypeEnum],
        "product_location_options": [enum.value for enum in ProductLocationEnum],
        "screen_title": "Expiring soon" if is_soon_view else "Inventory",
        "screen_subtitle": (
            "Use this view to clear items before they go bad."
            if is_soon_view
            else "Track what you have, what is running low, and what needs attention."
        ),
        "page_eyebrow": "Urgency view" if is_soon_view else "Inventory management",
        "page_headline": page_headline,
        "page_copy": page_copy,
        "page_meta_description": page_meta_description,
        "flash": request.query_params.get("flash"),
        "flash_level": request.query_params.get("flash_level", "success"),
    }


def _empty_form_data() -> dict[str, str]:
    """Return the default values for the create form."""
    return {
        "product_name": "",
        "description": "",
        "quantity": "1",
        "unit": ProductUnitEnum.GRAM.value,
        "expiry_date": "",
        "expiry_date_date": format_date_display(datetime.now(tz=config.brussels_tz)),
        "product_location": ProductLocationEnum.BIG_FREEZER.value,
        "product_type": ProductTypeEnum.MEAT.value,
        "submission_id": str(uuid4()),
    }


def _form_data_from_product(product: ProductRead) -> dict[str, str]:
    """Build form defaults from an existing product."""
    return {
        "product_name": product.product_name,
        "description": product.description,
        "quantity": str(product.quantity),
        "unit": product.unit.value,
        "expiry_date": product.expiry_date.isoformat(),
        "expiry_date_date": format_date_display(product.expiry_date),
        "product_location": product.product_location.value,
        "product_type": product.product_type.value,
    }


def _render_form_page(
    *,
    request: Request,
    title: str,
    submit_label: str,
    action_url: str,
    form_data: dict[str, str],
    errors: dict[str, str] | None = None,
    expiry_warning: bool = False,
    active_nav: str = "add",
    return_to: str | None = None,
    product: Product | None = None,
    reselect_photo: bool = False,
    analyze_label: bool = True,
    completed_add: ProductSubmission | None = None,
) -> HTMLResponse:
    """Render the shared product form page."""
    form_errors = errors or {}
    action_verb = "Update" if submit_label.startswith("Save") else "Add"
    photo_url = None
    if product is not None:
        path = product_photo_path(product.image_location)
        with suppress(OSError):
            if path is not None and path.is_file():
                photo_url = _url_path_for(request, "get_product_photo", product_id=product.id)

    return templates.TemplateResponse(
        request=request,
        name="inventory/form_page.html",
        context={
            "title": title,
            "screen_title": title,
            "screen_subtitle": f"{action_verb} item details, quantity, expiry, and storage.",
            "meta_description": f"{action_verb} a FrozenVault inventory item with expiry and storage details.",
            "submit_label": submit_label,
            "action_url": action_url,
            "form_data": form_data,
            "errors": form_errors,
            "expiry_warning": expiry_warning,
            "is_edit": action_verb == "Update",
            "active_nav": active_nav,
            "return_to": _safe_return_to(
                return_to, fallback=_url_path_for(request, "inventory_home")
            ),
            "flash": FORM_ERROR_FLASH if form_errors else None,
            "flash_level": "error",
            "photo_url": photo_url,
            **_photo_upload_context(request),
            "reselect_photo": reselect_photo,
            "analyze_label": analyze_label,
            "completed_add": completed_add is not None,
            "saved_edit_url": (
                _url_path_with_query(
                    request,
                    "edit_product_page",
                    query_params={"return_to": return_to},
                    product_id=completed_add.product_id,
                )
                if completed_add is not None and completed_add.product_id is not None
                else None
            ),
            "unit_options": [enum.value for enum in ProductUnitEnum],
            "product_type_options": [enum.value for enum in ProductTypeEnum],
            "product_location_options": [enum.value for enum in ProductLocationEnum],
        },
        headers={"Cache-Control": "no-store"} if action_verb == "Add" else None,
        status_code=HTTP_409_CONFLICT if completed_add is not None else HTTP_200_OK,
    )


def _render_inventory_page(request: Request, context: dict[str, Any]) -> HTMLResponse:
    """Render inventory results without adding a Back step for an identical URL."""
    headers = {"Vary": "HX-Current-URL"}
    with suppress(ValueError):
        current_url = urlsplit(request.headers.get("HX-Current-URL", ""))
        if current_url.path == request.url.path and dict(
            parse_qsl(current_url.query, keep_blank_values=True)
        ) == dict(request.query_params):
            headers["HX-Push-Url"] = "false"
    return templates.TemplateResponse(
        request=request, name="inventory/index.html", context=context, headers=headers
    )


def _render_missing_product(request: Request, return_to: str | None) -> HTMLResponse:
    """Offer a way back when an inventory card or edit form is stale."""
    return templates.TemplateResponse(
        request=request,
        name="inventory/product_unavailable.html",
        context={
            "screen_title": "Product no longer available",
            "screen_subtitle": "It may have been removed since you opened it.",
            "return_to": _safe_return_to(
                return_to, fallback=_url_path_for(request, "inventory_home")
            ),
        },
        status_code=HTTP_404_NOT_FOUND,
        headers={"Cache-Control": "no-store"},
    )


def _render_more_page(request: Request) -> HTMLResponse:
    """Render the lightweight utility page shown from the bottom navigation."""
    return templates.TemplateResponse(
        request=request,
        name="more/index.html",
        context={
            "active_nav": "more",
            "screen_title": "Tools",
            "screen_subtitle": "Runtime status, API docs, and the next capabilities planned for this app.",
        },
    )


def _render_deployment_status_page(request: Request) -> HTMLResponse:
    """Render the deployment status utility page."""
    return templates.TemplateResponse(
        request=request,
        name="more/deployment.html",
        context={
            "active_nav": "more",
            "screen_title": "Runtime status",
            "screen_subtitle": "Deployment and runtime metadata for this FrozenVault instance.",
            "deployment_info": get_deployment_info(request),
        },
    )


def _get_home_context(*, request: Request, session: SessionDependency) -> dict[str, Any]:
    """Build the dedicated welcome dashboard context."""
    context = _get_inventory_context(
        request=request,
        session=session,
        q="",
        product_type="",
        product_location="",
        urgency="all",
        sort="newest",
        limit=5,
        active_nav="home",
    )
    expired_preview_response = product_crud.get_multi_filtered_paginated(
        session=session,
        limit=4,
        offset=0,
        urgency="expired",
        order_by=OrderByEnum.EXPIRY_DATE,
        ascending=True,
    )
    expired_preview = [ProductRead.from_model(product) for product in expired_preview_response.data]
    soon_preview_response = product_crud.get_multi_filtered_paginated(
        session=session,
        limit=max(4 - len(expired_preview), 0),
        offset=0,
        urgency="soon",
        order_by=OrderByEnum.EXPIRY_DATE,
        ascending=True,
    )
    urgent_preview = expired_preview + [
        ProductRead.from_model(product) for product in soon_preview_response.data
    ]
    freezer_summary = product_crud.get_freezer_analytics(session=session)["all"]
    context.update(
        {
            "screen_title": "Welcome",
            "screen_subtitle": "See what needs attention, then jump straight into the right task.",
            "freezer_summary": freezer_summary,
            "freezer_analytics_url": _url_path_for(request, "freezer_analytics_page"),
            "urgent_preview": urgent_preview[:4],
            "recent_preview": context["products"][:5],
        }
    )
    return context


def _validation_errors(exc: ValidationError) -> dict[str, str]:
    """Convert Pydantic validation errors into a field-indexed dictionary."""
    errors = {}
    for error in exc.errors():
        location = error.get("loc", [])
        field_name = str(location[-1]) if location else "__all__"
        errors[field_name] = error.get("msg", "Invalid value")
    return errors


def _product_from_form(
    *,
    product_name: str,
    description: str,
    quantity: str,
    unit: str,
    expiry_date: str,
    product_location: str,
    product_type: str,
) -> dict[str, str]:
    """Return a product payload dictionary from form submissions."""
    return {
        "product_name": product_name,
        "description": description,
        "quantity": quantity,
        "unit": unit,
        "expiry_date": expiry_date,
        "product_location": product_location,
        "product_type": product_type,
    }


def _coalesce_expiry_date(*, expiry_date: str, expiry_date_date: str) -> str:
    """Validate a web date and keep support for existing ISO form submissions."""
    date_value = expiry_date_date.strip()
    if not date_value:
        return expiry_date.strip()
    if re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", date_value):
        day, month, year = date_value.split("/")
        date_value = f"{year}-{month}-{day}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date_value):
        raise ValueError(DATE_INPUT_ERROR)
    return f"{date.fromisoformat(date_value).isoformat()}T23:59:59"


def _missing_field_errors(form_data: dict[str, str]) -> dict[str, str]:
    """Return inline errors for empty required fields in HTML form submissions."""
    required_fields = {
        "product_name",
        "quantity",
        "unit",
        "expiry_date",
        "product_location",
        "product_type",
    }
    return {
        field_name: "Field required"
        for field_name, value in form_data.items()
        if field_name in required_fields and not str(value).strip()
    }


@inventory_web_router.get("/", response_class=HTMLResponse, name="home_page")
async def home_page(request: Request, session: SessionDependency) -> HTMLResponse:
    """Render the welcome dashboard page."""
    context = _get_home_context(request=request, session=session)
    return templates.TemplateResponse(request=request, name="home/index.html", context=context)


@inventory_web_router.get(
    "/web/analytics", response_class=HTMLResponse, name="freezer_analytics_page"
)
def freezer_analytics_page(
    request: Request, session: SessionDependency, scope: Annotated[str, Query()] = "all"
) -> HTMLResponse:
    """Render inventory analytics for all locations or the selected location."""
    selected_scope = scope if scope in FREEZER_ANALYTICS_SCOPES else "all"
    summary_key, scope_label = FREEZER_ANALYTICS_SCOPES[selected_scope]
    analytics = product_crud.get_freezer_analytics(session=session)
    summary = analytics[summary_key]

    scope_options = [
        {
            "key": key,
            "label": label,
            "entry_count": analytics[analytics_key]["entry_count"],
            "url": _url_path_with_query(
                request, "freezer_analytics_page", query_params={"scope": key}
            ),
        }
        for key, (analytics_key, label) in FREEZER_ANALYTICS_SCOPES.items()
    ]
    comparison_locations = [
        (label, analytics[location_key]["detailed_type_totals"])
        for location_key, label in FREEZER_ANALYTICS_SCOPES.values()
        if selected_scope == "all" and location_key != "all"
    ]
    return templates.TemplateResponse(
        request=request,
        name="analytics/index.html",
        context={
            "active_nav": "analytics",
            "screen_title": "Inventory dashboard",
            "screen_subtitle": "See what you have in each freezer and the refrigerator.",
            "scope_label": scope_label,
            "selected_scope": selected_scope,
            "scope_options": scope_options,
            "summary": summary,
            "comparison_locations": comparison_locations,
        },
    )


@inventory_web_router.get("/web/inventory", response_class=HTMLResponse, name="inventory_home")
async def inventory_home(
    request: Request,
    session: SessionDependency,
    q: str = Query(default=""),
    product_type: str = Query(default=""),
    product_location: str = Query(default=""),
    expiry_from: str = "",
    expiry_to: str = "",
    urgency: str = Query(default="all"),
    sort: str = Query(default="newest"),
    limit: int = Query(default=DEFAULT_LIMIT, ge=LIMIT_STEP),
) -> HTMLResponse:
    """Render the dedicated inventory management page."""
    context = _get_inventory_context(
        request=request,
        session=session,
        q=q,
        product_type=product_type,
        product_location=product_location,
        expiry_from=expiry_from,
        expiry_to=expiry_to,
        urgency=urgency,
        sort=sort,
        limit=limit,
        active_nav="inventory",
    )
    return _render_inventory_page(request, context)


@inventory_web_router.get("/web/inventory/soon", response_class=HTMLResponse)
async def inventory_soon(
    request: Request,
    session: SessionDependency,
    q: str = Query(default=""),
    product_type: str = Query(default=""),
    product_location: str = Query(default=""),
    expiry_from: str = "",
    expiry_to: str = "",
    urgency: str = Query(default="soon"),
    sort: str = Query(default="expiry"),
    limit: int = Query(default=DEFAULT_LIMIT, ge=LIMIT_STEP),
) -> HTMLResponse:
    """Render the urgency-focused inventory page."""
    context = _get_inventory_context(
        request=request,
        session=session,
        q=q,
        product_type=product_type,
        product_location=product_location,
        expiry_from=expiry_from,
        expiry_to=expiry_to,
        urgency=urgency,
        sort=sort,
        limit=limit,
        active_nav="soon",
    )
    return _render_inventory_page(request, context)


@inventory_web_router.get("/web/more", response_class=HTMLResponse)
async def more_page(request: Request) -> HTMLResponse:
    """Render the utility and future-tools screen."""
    return _render_more_page(request)


@inventory_web_router.get("/web/more/deployment", response_class=HTMLResponse)
async def deployment_status_page(request: Request) -> HTMLResponse:
    """Render deployment metadata from the Tools screen."""
    return _render_deployment_status_page(request)


@inventory_web_router.get(
    "/web/inventory/list", response_class=HTMLResponse, name="render_inventory_list_fragment"
)
async def render_inventory_list_fragment(
    request: Request,
    session: SessionDependency,
    q: str = Query(default=""),
    product_type: str = Query(default=""),
    product_location: str = Query(default=""),
    expiry_from: str = "",
    expiry_to: str = "",
    urgency: str = Query(default="all"),
    sort: str = Query(default="newest"),
    limit: int = Query(default=DEFAULT_LIMIT, ge=LIMIT_STEP),
) -> HTMLResponse:
    """Render the inventory list fragment used by HTMX interactions."""
    context = _get_inventory_context(
        request=request,
        session=session,
        q=q,
        product_type=product_type,
        product_location=product_location,
        expiry_from=expiry_from,
        expiry_to=expiry_to,
        urgency=urgency,
        sort=sort,
        limit=limit,
        active_nav="soon" if urgency in {"soon", "expired"} else "inventory",
    )
    context["current_url"] = _with_query_params(
        context["filter_action_url"], **_list_query_params(context["filters"])
    )
    return templates.TemplateResponse(
        request=request, name="inventory/_product_list.html", context=context
    )


@inventory_web_router.get("/web/inventory/new", response_class=HTMLResponse)
async def new_product_page(
    request: Request, return_to: str | None = Query(default=None)
) -> HTMLResponse:
    """Render the add-product page."""
    safe_return_to = _safe_return_to(return_to, fallback=_url_path_for(request, "home_page"))
    return _render_form_page(
        request=request,
        title="Add product",
        submit_label="Create product",
        action_url=_url_path_for(request, "create_product_page"),
        form_data=_empty_form_data(),
        active_nav="add",
        return_to=safe_return_to,
    )


@inventory_web_router.post("/web/inventory/analyze-label")
def analyze_product_label(
    request: Request, photo: Annotated[UploadFile, File()]
) -> ProductLabelExtraction:
    """Preview suggestions for a label without saving the photo or product."""
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(status_code=HTTP_403_FORBIDDEN)
    if not config.gemini_api_key:
        raise HTTPException(status_code=HTTP_503_SERVICE_UNAVAILABLE, detail=LABEL_UNAVAILABLE)

    try:
        image_bytes = product_photo_jpeg(photo.file)
    except ProductPhotoError as exc:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        return extract_product_label(
            image_bytes=image_bytes,
            mime_type="image/jpeg",
            api_key=config.gemini_api_key.get_secret_value(),
            model=PRODUCT_LABEL_MODEL,
        )
    except (APIError, httpx.RequestError, TypeError, ValueError) as exc:
        logger.warning("Product label analysis failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=HTTP_503_SERVICE_UNAVAILABLE, detail=LABEL_UNAVAILABLE
        ) from exc


def _submission_fingerprint(form_data: dict[str, str], photos: list[BinaryIO]) -> str:
    """Compare the submitted fields and photos without retaining a second copy."""
    photo_digests = []
    for photo in photos:
        photo_digests.append(sha256(photo.read(MAX_PHOTO_BYTES + 1)).hexdigest())
        photo.seek(0)
    return sha256(json.dumps([form_data, photo_digests], sort_keys=True).encode()).hexdigest()


@inventory_web_router.post("/web/inventory", response_class=Response, name="create_product_page")
def create_product_page(
    request: Request,
    session: SessionDependency,
    product_name: str = Form(default=""),
    description: str = Form(default=""),
    quantity: str = Form(default=""),
    unit: str = Form(default=""),
    expiry_date: str = Form(default=""),
    expiry_date_date: str = Form(default=""),
    confirm_expiry_date: Annotated[str, Form()] = "",
    product_location: str = Form(default=""),
    product_type: str = Form(default=""),
    return_to: str | None = Form(default=None),
    product_photo: Annotated[UploadFile | None, File()] = None,
    camera_photo: Annotated[UploadFile | None, File()] = None,
    *,
    analyze_label: Annotated[bool, Form()] = False,
    show_confirmation: Annotated[bool, Form()] = False,
    submission_id: Annotated[UUID | None, Form()] = None,
) -> Response:
    """Create a product from the mobile form and redirect back home."""
    safe_return_to = _safe_return_to(return_to, fallback=_url_path_for(request, "home_page"))
    form_data = _product_from_form(
        product_name=product_name,
        description=description,
        quantity=quantity,
        unit=unit,
        expiry_date=expiry_date_date.strip() or expiry_date,
        product_location=product_location,
        product_type=product_type,
    )
    form_data["expiry_date_date"] = expiry_date_date.strip() or expiry_date.strip()[:10]
    photos = [upload.file for upload in (product_photo, camera_photo) if upload and upload.filename]
    submission = None
    if submission_id is not None:
        fingerprint = _submission_fingerprint(form_data, photos)
        # The product's commit records the submission; validation failures roll both back.
        submission = ProductSubmission(id=submission_id, fingerprint=fingerprint)
        session.add(submission)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            saved_submission = session.get(ProductSubmission, submission_id)
            if saved_submission is None:
                raise
            if saved_submission.fingerprint == fingerprint:
                return _mutation_response(
                    request=request,
                    return_to=safe_return_to,
                    message="This add was already processed",
                    show_confirmation=show_confirmation,
                )
            form_data["submission_id"] = str(submission_id)
            return _render_form_page(
                request=request,
                title="Add product",
                submit_label="Create product",
                action_url=_url_path_for(request, "create_product_page"),
                form_data=form_data,
                return_to=safe_return_to,
                completed_add=saved_submission,
                reselect_photo=bool(photos),
            )

    errors = _missing_field_errors(form_data)
    if len(photos) > 1:
        errors["product_photo"] = "Choose or take one photo."
    try:
        form_data["expiry_date"] = _coalesce_expiry_date(
            expiry_date=expiry_date, expiry_date_date=expiry_date_date
        )
    except ValueError:
        errors["expiry_date"] = DATE_INPUT_ERROR

    create_schema = None
    if not errors:
        try:
            create_schema = ProductCreate.model_validate(form_data)
        except ValidationError as exc:
            errors = _validation_errors(exc)

    expiry_warning = False
    if create_schema is not None:
        vendor_expiry = create_schema.expiry_date
        if vendor_expiry.tzinfo is not None:
            vendor_expiry = vendor_expiry.astimezone(config.brussels_tz)
        expiry_day = vendor_expiry.date()
        form_data["expiry_date_date"] = format_date_display(expiry_day)
        expiry_warning = (
            expiry_day < datetime.now(tz=config.brussels_tz).date()
            and confirm_expiry_date != form_data["expiry_date_date"]
        )
        if not expiry_warning:
            try:
                product_crud.create(
                    session=session,
                    obj_in=create_schema,
                    photo=photos[0] if photos else None,
                    submission=submission,
                )
            except (InvalidProductLocationError, InvalidProductTypeError) as exc:
                errors["__all__"] = str(exc)
            except ProductPhotoError as exc:
                errors["product_photo"] = str(exc)
            else:
                return _mutation_response(
                    request=request,
                    return_to=safe_return_to,
                    message="Product created successfully",
                    show_confirmation=show_confirmation,
                )

    if submission_id is not None:
        session.rollback()
    form_data["submission_id"] = str(submission_id or uuid4())
    return _render_form_page(
        request=request,
        title="Add product",
        submit_label="Create product",
        action_url=_url_path_for(request, "create_product_page"),
        form_data=form_data,
        errors=errors,
        expiry_warning=expiry_warning,
        active_nav="add",
        return_to=safe_return_to,
        reselect_photo=bool(photos),
        analyze_label=analyze_label,
    )


@inventory_web_router.get("/web/inventory/{product_id}/photo")
def get_product_photo(product_id: int, session: SessionDependency) -> Response:
    """Serve the saved photo for a product, if it still exists."""
    product = product_crud.get(session=session, row_id=product_id)
    path = product_photo_path(product.image_location) if product is not None else None
    if path is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail="Product photo not found.")

    try:
        content = path.read_bytes()
    except OSError as exc:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND, detail="Product photo not found."
        ) from exc

    return Response(
        content, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"}
    )


@inventory_web_router.get("/web/inventory/{product_id}/edit", response_class=HTMLResponse)
async def edit_product_page(
    request: Request,
    product_id: int,
    session: SessionDependency,
    return_to: str | None = Query(default=None),
) -> HTMLResponse:
    """Render the edit page for a single product."""
    product = product_crud.get(session=session, row_id=product_id)
    if product is None:
        return _render_missing_product(request, return_to)

    product_view = ProductRead.from_model(product)
    form_data = _form_data_from_product(product_view)
    return _render_form_page(
        request=request,
        title=f"Edit {product_view.product_name}",
        submit_label="Save changes",
        action_url=_url_path_for(request, "update_product_page", product_id=product_id),
        form_data=form_data,
        active_nav="add",
        return_to=return_to,
        product=product,
    )


def _render_quantity(
    request: Request,
    product_id: int,
    product: Product | None,
    return_to: str,
    *,
    message: str = "",
    status_code: int = HTTP_200_OK,
) -> HTMLResponse:
    """Render the confirmed state of a single quantity control."""
    return templates.TemplateResponse(
        request=request,
        name="inventory/_product_quantity.html",
        context={
            "product": ProductRead.from_model(product) if product is not None else None,
            "product_id": product_id,
            "current_url": return_to,
            "quantity_message": message,
        },
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@inventory_web_router.get("/web/inventory/{product_id}/quantity", response_class=HTMLResponse)
def refresh_product_quantity(
    request: Request,
    product_id: int,
    session: SessionDependency,
    return_to: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Read the saved quantity after an interrupted adjustment."""
    safe_return_to = _safe_return_to(return_to, fallback=_url_path_for(request, "inventory_home"))
    product = product_crud.get(session=session, row_id=product_id)
    if product is None:
        return _render_quantity(
            request, product_id, None, safe_return_to, status_code=HTTP_404_NOT_FOUND
        )
    return _render_quantity(request, product_id, product, safe_return_to)


@inventory_web_router.post("/web/inventory/{product_id}/quantity", response_class=Response)
def adjust_product_quantity(
    request: Request,
    product_id: int,
    session: SessionDependency,
    delta: Annotated[Literal["-1", "1"], Form()],
    return_to: Annotated[str | None, Form()] = None,
    fragment: Annotated[bool, Query()] = False,
) -> Response:
    """Change one counted unit without opening the full edit form."""
    safe_return_to = _safe_return_to(return_to, fallback=_url_path_for(request, "inventory_home"))
    adjusted = product_crud.adjust_quantity(session, product_id, -1 if delta == "-1" else 1)
    product = product_crud.get(session=session, row_id=product_id)
    if product is None:
        if fragment:
            return _render_quantity(
                request, product_id, None, safe_return_to, status_code=HTTP_404_NOT_FOUND
            )
        return _render_missing_product(request, safe_return_to)

    message = ""
    if not adjusted:
        if product.unit not in QUICK_QUANTITY_UNITS:
            message = "Quick adjustments are only available for pieces and boxes."
        elif delta == "-1":
            message = "Use Delete to remove the last unit."
        else:
            message = "The maximum quantity has been reached."

    if fragment:
        return _render_quantity(
            request,
            product_id,
            product,
            safe_return_to,
            message=message,
            status_code=HTTP_409_CONFLICT if message else HTTP_200_OK,
        )
    return RedirectResponse(
        url=_with_query_params(
            safe_return_to,
            flash=message or "Quantity updated",
            flash_level="error" if message else "success",
        ),
        status_code=HTTP_303_SEE_OTHER,
    )


@inventory_web_router.post(
    "/web/inventory/{product_id}", response_class=Response, name="update_product_page"
)
async def update_product_page(
    request: Request,
    product_id: int,
    session: SessionDependency,
    product_name: str = Form(default=""),
    description: str = Form(default=""),
    quantity: str = Form(default=""),
    unit: str = Form(default=""),
    product_location: str = Form(default=""),
    product_type: str = Form(default=""),
    return_to: str | None = Form(default=None),
    *,
    show_confirmation: Annotated[bool, Form()] = False,
) -> Response:
    """Update a product from the mobile form and redirect back home."""
    product = product_crud.get(session=session, row_id=product_id)
    if product is None:
        return _render_missing_product(request, return_to)

    form_data = _product_from_form(
        product_name=product_name,
        description=description,
        quantity=quantity,
        unit=unit,
        expiry_date=product.expiry_date.isoformat(),
        product_location=product_location,
        product_type=product_type,
    )
    form_data["expiry_date_date"] = format_date_display(product.expiry_date)
    missing_errors = _missing_field_errors(form_data)
    if missing_errors:
        return _render_form_page(
            request=request,
            title=f"Edit {form_data['product_name'] or product.name}",
            submit_label="Save changes",
            action_url=_url_path_for(request, "update_product_page", product_id=product_id),
            form_data=form_data,
            errors=missing_errors,
            active_nav="add",
            return_to=return_to,
            product=product,
        )

    try:
        update_schema = ProductUpdate.model_validate(form_data)
        update_schema.validate_against_existing_product(product)
    except (InvalidExpiryDateError, ValidationError) as exc:
        errors = (
            {"expiry_date": str(exc)}
            if isinstance(exc, InvalidExpiryDateError)
            else _validation_errors(exc)
        )
        return _render_form_page(
            request=request,
            title=f"Edit {product.name}",
            submit_label="Save changes",
            action_url=_url_path_for(request, "update_product_page", product_id=product_id),
            form_data=form_data,
            errors=errors,
            active_nav="add",
            return_to=return_to,
            product=product,
        )

    try:
        product_crud.update(session=session, row_id=product_id, obj_in=update_schema)
    except (NoResultFound, StaleDataError):
        session.rollback()
        return _render_missing_product(request, return_to)
    except (InvalidProductLocationError, InvalidProductTypeError) as exc:
        return _render_form_page(
            request=request,
            title=f"Edit {form_data['product_name']}",
            submit_label="Save changes",
            action_url=_url_path_for(request, "update_product_page", product_id=product_id),
            form_data=form_data,
            errors={"__all__": str(exc)},
            active_nav="add",
            return_to=return_to,
            product=product,
        )

    return _mutation_response(
        request=request,
        return_to=_safe_return_to(return_to, fallback=_url_path_for(request, "inventory_home")),
        message="Product updated successfully",
        show_confirmation=show_confirmation,
    )


@inventory_web_router.post("/web/inventory/{product_id}/delete", response_class=Response)
async def delete_product_page(
    request: Request,
    product_id: int,
    session: SessionDependency,
    return_to: str | None = Form(default=None),
    *,
    show_confirmation: Annotated[bool, Form()] = False,
) -> Response:
    """Delete a product from the web UI and redirect back home."""
    try:
        product_crud.remove(session=session, row_id=product_id)
    except (NoResultFound, StaleDataError):
        session.rollback()
        return _render_missing_product(request, return_to)
    return _mutation_response(
        request=request,
        return_to=return_to,
        message="Product deleted successfully",
        show_confirmation=show_confirmation,
    )
