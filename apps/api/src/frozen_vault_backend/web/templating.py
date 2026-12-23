"""Template and static asset helpers for the server-rendered web UI."""

from datetime import date, datetime, timedelta
from typing import Any

from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from frozen_vault_backend.config import ROOT_DIR, config
from frozen_vault_backend.orm.constants import (
    MAX_QUICK_QUANTITY,
    PRODUCT_TYPE_CATEGORY,
    QUICK_QUANTITY_UNITS,
)
from frozen_vault_backend.orm.enums.base_enums import ProductTypeEnum

FRONTEND_DIR = ROOT_DIR.parent / "frontend"
STATIC_DIR = FRONTEND_DIR / "static"
TEMPLATE_DIR = FRONTEND_DIR / "templates"


def format_datetime_display(value: datetime | str) -> str:
    """Display a Brussels timestamp or pass through missing deployment metadata."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return value
        value = parsed
    if value.tzinfo is not None:
        value = value.astimezone(config.brussels_tz)
    return f"{format_date_display(value.date())} {value:%H:%M}"


def format_date_display(value: datetime | date | str) -> str:
    """Format a date or ISO calendar date as DD/MM/YYYY."""
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(config.brussels_tz)
        value = value.date()
    return f"{value.day:02d}/{value.month:02d}/{value.year:04d}"


def expiry_status(value: datetime) -> str:
    """Return the visual expiry status for a product."""
    current_time = datetime.now(tz=config.brussels_tz)
    normalised_value = value.astimezone(config.brussels_tz)

    if normalised_value < current_time:
        return "expired"
    if normalised_value <= current_time + timedelta(days=3):
        return "expiring-soon"
    return "fresh"


def expiry_status_label(value: datetime) -> str:
    """Return the user-facing label for an expiry status."""
    status = expiry_status(value)
    if status == "expired":
        return "Expired"
    if status == "expiring-soon":
        return "Expiring soon"
    return "Fresh"


_PRODUCT_TYPE_VISUALS: dict[str, dict[str, str]] = {
    "poultry 🍗": {"icon": "fire", "tone": "sunset", "label": "Poultry"},
    "meat 🥩": {"icon": "cube", "tone": "berry", "label": "Meat"},
    "fish 🐟": {"icon": "sparkles", "tone": "ocean", "label": "Fish"},
    "seafood 🍱": {"icon": "circle-stack", "tone": "violet", "label": "Seafood"},
    "vegetable 🥦": {"icon": "shopping-bag", "tone": "garden", "label": "Vegetable"},
    "liquid 💧": {"icon": "beaker", "tone": "sky", "label": "Liquid"},
    "fruit 🍓": {"icon": "sun", "tone": "rose", "label": "Fruit"},
    "dessert 🍨": {"icon": "cake", "tone": "gold", "label": "Dessert"},
    "dairy 🥛": {"icon": "archive-box", "tone": "ice", "label": "Dairy"},
    "preparations 🍲": {"icon": "circle-stack", "tone": "violet", "label": "Preparation"},
}


def product_type_option_label(value: str) -> str:
    """Show the singular Preparation label with its existing option value."""
    return "Preparation 🍲" if value == ProductTypeEnum.PREPARATIONS else value


def product_type_visual(value: Any) -> dict[str, str]:
    """Return the icon, tone, and simplified label for a product type."""
    raw_value = getattr(value, "value", value)
    try:
        product_type = ProductTypeEnum(raw_value)
    except ValueError:
        return {"icon": "box", "tone": "neutral", "label": str(raw_value).title()}

    category = PRODUCT_TYPE_CATEGORY.get(product_type, product_type)
    visual = _PRODUCT_TYPE_VISUALS.get(category.value, {"icon": "box", "tone": "neutral"})
    label = product_type_option_label(product_type.value).rsplit(" ", maxsplit=1)[0].title()
    return {**visual, "label": label}


def product_location_label(value: Any) -> str:
    """Return a compact title-cased label for a product location."""
    raw_value = getattr(value, "value", value)
    return str(raw_value).title()


_COUNT_UNIT_LABELS = {"boxes": ("box", "es"), "bottles": ("bottle", "s"), "pieces": ("piece", "s")}


def product_unit_label(value: str, quantity: int | None = None) -> str:
    """Show an optional plural suffix in selectors or use the actual quantity."""
    unit = str(getattr(value, "value", value))
    if unit not in _COUNT_UNIT_LABELS:
        return unit
    singular, suffix = _COUNT_UNIT_LABELS[unit]
    if quantity is None:
        return f"{singular}({suffix})"
    return singular if quantity == 1 else unit


def format_weight(grams: int) -> str:
    """Format a known gram quantity without changing its stored unit."""
    if grams < 1000:
        return f"{grams} g"
    return f"{grams / 1000:g} kg"


def url_path_for(request: Request, route_name: str, **path_params: object) -> str:
    """Return a local route URL as a path-only value for proxy-safe HTML."""
    return request.url_for(route_name, **path_params).path


def static_asset_version(path: str) -> str:
    """Return a cache-busting version for static assets."""
    if config.commit_sha:
        return config.commit_sha

    try:
        return str(int((STATIC_DIR / path).stat().st_mtime))
    except OSError:
        return "local"


templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
templates.env.globals.update(
    config=config,
    format_datetime_display=format_datetime_display,
    format_date_display=format_date_display,
    expiry_status=expiry_status,
    expiry_status_label=expiry_status_label,
    product_type_visual=product_type_visual,
    product_type_option_label=product_type_option_label,
    product_location_label=product_location_label,
    product_unit_label=product_unit_label,
    quick_quantity_units=QUICK_QUANTITY_UNITS,
    max_quick_quantity=MAX_QUICK_QUANTITY,
    format_weight=format_weight,
    url_path_for=url_path_for,
    static_asset_version=static_asset_version,
)
