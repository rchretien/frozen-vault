"""Tests for the server-rendered inventory UI."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from html import unescape
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pillow_heif import from_pillow
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from frozen_vault_backend.api.product_label import ProductLabelExtraction
from frozen_vault_backend.config import config
from frozen_vault_backend.orm.database import SessionLocal
from frozen_vault_backend.orm.enums.base_enums import (
    ProductLocationEnum,
    ProductTypeEnum,
    ProductUnitEnum,
)
from frozen_vault_backend.orm.models.db_models import Product
from frozen_vault_backend.product_photos import PHOTO_SIZE
from frozen_vault_backend.web.routes import inventory_web_routes


def _html_form_payload(**overrides: Any) -> dict[str, str]:
    """Build form-urlencoded data for the mobile HTML forms."""
    payload = {
        "product_name": "Greek Yogurt",
        "description": "Protein-rich yogurt",
        "quantity": "2",
        "unit": ProductUnitEnum.BOXES.value,
        "expiry_date_date": (datetime.now(tz=config.brussels_tz) + timedelta(days=5)).strftime(
            "%d/%m/%Y"
        ),
        "product_location": ProductLocationEnum.REFRIGERATOR.value,
        "product_type": ProductTypeEnum.DAIRY.value,
    }
    payload.update(overrides)
    return payload


def _create_product_through_api(
    client: TestClient,
    product_name: str,
    product_location: str = ProductLocationEnum.REFRIGERATOR.value,
    *,
    quantity: int = 1,
    unit: str = ProductUnitEnum.BOXES.value,
    product_type: str = ProductTypeEnum.FRUIT.value,
    expiry_date: datetime | None = None,
) -> int:
    """Create a product through the JSON API and return its identifier."""
    payload = {
        "product_name": product_name,
        "description": f"{product_name} description",
        "quantity": quantity,
        "unit": unit,
        "expiry_date": (
            expiry_date or datetime.now(tz=config.brussels_tz) + timedelta(days=4)
        ).isoformat(),
        "product_location": product_location,
        "product_type": product_type,
    }
    response = client.post("/inventory/create", json=payload)
    assert response.status_code == httpx.codes.CREATED
    return response.json()["product_id"]


def test_home_page_renders_welcome_dashboard(client: TestClient) -> None:
    """The root page should render the welcome dashboard instead of the full inventory grid."""
    response = client.get("/")

    assert response.status_code == httpx.codes.OK
    assert "Welcome back" in response.text
    assert "Open inventory" in response.text
    assert 'id="inventory-controls"' not in response.text
    assert "Inventory freshness summary" in response.text
    assert "fridgeBody" not in response.text
    assert "Home" in response.text


def test_home_page_summarizes_all_locations(client: TestClient) -> None:
    """The dashboard should preview combined analytics for every storage location."""
    _create_product_through_api(
        client,
        "Berries",
        ProductLocationEnum.BIG_FREEZER.value,
        quantity=1500,
        unit=ProductUnitEnum.GRAM.value,
    )
    _create_product_through_api(client, "Peas", ProductLocationEnum.SMALL_FREEZER.value)
    _create_product_through_api(client, "Milk")

    response = client.get("/")

    assert response.status_code == httpx.codes.OK
    assert "All locations" in response.text
    assert 'aria-label="Tracked entries: 3"' in response.text
    assert 'aria-label="Known weight: 1.5 kg"' in response.text
    assert '<a class="secondary-button" href="/web/analytics">' in response.text
    assert "View dashboard" in response.text


def test_freezer_analytics_page_renders_scoped_unit_safe_charts(client: TestClient) -> None:
    """Freezer analytics should render total and scoped metrics without mixing units."""
    expiry_date = datetime.now(tz=config.brussels_tz) + timedelta(days=4)
    _create_product_through_api(
        client,
        "Chicken Wings",
        ProductLocationEnum.BIG_FREEZER.value,
        quantity=1500,
        unit=ProductUnitEnum.GRAM.value,
        product_type=ProductTypeEnum.POULTRY.value,
        expiry_date=expiry_date,
    )
    _create_product_through_api(
        client,
        "chicken wing",
        ProductLocationEnum.BIG_FREEZER.value,
        quantity=500,
        unit=ProductUnitEnum.GRAM.value,
        product_type=ProductTypeEnum.POULTRY.value,
        expiry_date=expiry_date,
    )
    _create_product_through_api(
        client,
        "Peas",
        ProductLocationEnum.BIG_FREEZER.value,
        quantity=2,
        unit=ProductUnitEnum.BOXES.value,
        product_type=ProductTypeEnum.VEGETABLE.value,
        expiry_date=expiry_date + timedelta(days=1),
    )
    _create_product_through_api(
        client,
        "Stock",
        ProductLocationEnum.SMALL_FREEZER.value,
        quantity=3,
        unit=ProductUnitEnum.BOTTLES.value,
        product_type=ProductTypeEnum.LIQUID.value,
        expiry_date=expiry_date + timedelta(days=1),
    )
    _create_product_through_api(
        client,
        "Milk",
        ProductLocationEnum.REFRIGERATOR.value,
        quantity=300,
        unit=ProductUnitEnum.GRAM.value,
        product_type=ProductTypeEnum.DAIRY.value,
        expiry_date=expiry_date + timedelta(days=2),
    )

    response = client.get("/web/analytics")

    assert response.status_code == httpx.codes.OK
    assert "All locations overview" in response.text
    assert '<dt class="metric-label">Tracked entries</dt>' in response.text
    assert '<dt class="metric-label">Known weight</dt>' in response.text
    assert '<dt class="metric-label">Boxes</dt>' in response.text
    assert '<dt class="metric-label">Bottles</dt>' in response.text
    assert 'aria-label="Category quantity distribution"' in response.text
    assert 'aria-label="Product quantity distribution"' in response.text
    assert 'aria-label="Expiry date distribution"' in response.text
    assert f">{expiry_date.strftime('%d/%m/%Y')}</time>" in response.text
    assert 'aria-label="Product count"' in response.text
    assert '<div class="metric-pill analytics-kpi is-primary" role="group"' not in response.text
    assert "Poultry" in response.text
    assert "Chicken Wings" in response.text
    assert response.text.count('<details class="analytics-bar-row') >= 2
    assert "Made of" in response.text
    assert "chicken wing" in response.text
    assert "Big Freezer · expires" in response.text
    assert "2 kg" in response.text
    assert "Vegetable" in response.text
    assert "Liquid" in response.text
    assert "Dairy" in response.text
    assert 'href="/web/analytics?scope=refrigerator"' in response.text
    assert "Best-quality horizon" not in response.text
    assert "Needs attention" not in response.text

    big_freezer_response = client.get("/web/analytics", params={"scope": "big-freezer"})

    assert big_freezer_response.status_code == httpx.codes.OK
    assert "Big Freezer overview" in big_freezer_response.text
    assert "<dd>3</dd>" in big_freezer_response.text
    assert "<dd>0</dd>" in big_freezer_response.text

    small_freezer_response = client.get("/web/analytics", params={"scope": "small-freezer"})

    assert small_freezer_response.status_code == httpx.codes.OK
    assert "Small Freezer overview" in small_freezer_response.text
    assert "<dd>1</dd>" in small_freezer_response.text

    refrigerator_response = client.get("/web/analytics", params={"scope": "refrigerator"})

    assert refrigerator_response.status_code == httpx.codes.OK
    assert "Refrigerator overview" in refrigerator_response.text
    assert "300 g" in refrigerator_response.text


def test_freezer_analytics_groups_detailed_types_under_broad_categories(client: TestClient) -> None:
    """Detailed selections should remain visible while category totals stay broad."""
    detailed_types = {
        "Pork ribs": "pork 🐖",
        "Beef roast": "beef 🥩",
        "Chicken breast": "chicken 🍗",
        "Salmon fillet": "salmon 🐟",
        "Saithe fillet": "saithe 🐟",
    }
    for product_name, product_type in detailed_types.items():
        _create_product_through_api(
            client,
            product_name,
            ProductLocationEnum.BIG_FREEZER.value,
            quantity=100,
            unit=ProductUnitEnum.GRAM.value,
            product_type=product_type,
        )

    response = client.get("/web/analytics")

    assert response.status_code == httpx.codes.OK
    assert "3 categories" in response.text
    assert "Meat" in response.text
    assert "Poultry" in response.text
    assert "Fish" in response.text
    assert "Pork" in response.text
    assert "Beef" in response.text
    assert "Chicken" in response.text
    assert "Salmon" in response.text
    assert "Saithe" in response.text


def test_inventory_dashboard_compares_exact_types_by_location(client: TestClient) -> None:
    """Different products of the same type share unit-safe totals across locations."""
    pork = ProductTypeEnum.PORK
    grams = ProductUnitEnum.GRAM
    for name, location, quantity, unit, product_type in (
        ("Roast", ProductLocationEnum.REFRIGERATOR, 400, grams, ProductTypeEnum.MEAT),
        ("Ribs", ProductLocationEnum.BIG_FREEZER, 1200, grams, pork),
        ("Bacon", ProductLocationEnum.BIG_FREEZER, 2, ProductUnitEnum.PIECES, pork),
        ("Chops", ProductLocationEnum.SMALL_FREEZER, 800, grams, pork),
    ):
        product_id = _create_product_through_api(
            client,
            name,
            location.value,
            quantity=quantity,
            unit=unit.value,
            product_type=product_type.value,
        )
    with SessionLocal.begin() as session:
        product = session.get(Product, product_id)
        assert product is not None
        product.expiry_date -= timedelta(days=7)

    response = client.get("/web/analytics")

    assert response.status_code == httpx.codes.OK
    assert 'aria-labelledby="stock-by-type-title"' in response.text
    overview = response.text.split('aria-labelledby="stock-by-type-title"', 1)[1].split(
        "</section>", 1
    )[0]
    pork_quantities = overview.split(">Pork</h3>", 1)[1].split("</dl>", 1)[0]
    assert re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", pork_quantities) == [
        ("Total", "2 kg + 2 pieces"),
        ("Big Freezer", "1.2 kg + 2 pieces"),
        ("Small Freezer", "800 g"),
        ("Refrigerator", "None in stock"),
    ]
    assert ">Meat</h3>" in overview
    assert ">Expired</small>" in response.text

    small_freezer = client.get("/web/analytics", params={"scope": "small-freezer"})

    scoped_overview = small_freezer.text.split('aria-labelledby="stock-by-type-title"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "<dd>800 g</dd>" in scoped_overview
    assert ">Meat</h3>" not in scoped_overview
    assert "2 pieces" not in scoped_overview


def test_inventory_dashboard_is_in_primary_navigation(client: TestClient) -> None:
    """The dashboard is reachable from inventory and marked current on its own page."""
    nav_link = (
        r'<a [^>]+href="/web/analytics"(?P<attributes>[^>]*)>\s*'
        r"<svg[^>]*>.*?</svg>\s*<span>Stats</span>"
    )
    inventory = re.search(nav_link, client.get("/web/inventory").text, re.DOTALL)
    dashboard_page = client.get("/web/analytics").text
    dashboard = re.search(nav_link, dashboard_page, re.DOTALL)

    assert inventory is not None
    assert dashboard is not None
    assert 'aria-current="page"' not in inventory["attributes"]
    assert 'aria-current="page"' in dashboard["attributes"]
    assert dashboard_page.index("No products in this scope") < dashboard_page.index(
        "Inventory details"
    )


def test_home_page_uses_path_only_local_urls(client: TestClient) -> None:
    """Local assets and links should not emit absolute HTTP URLs behind HTTPS proxies."""
    response = client.get("/")

    assert response.status_code == httpx.codes.OK
    assert 'href="/static/css/app.css' in response.text
    assert 'src="/static/js/app.js?v=' in response.text
    assert "http://testserver" not in response.text


@pytest.mark.parametrize("from_home", [False, True])
def test_prefixed_edit_keeps_back_cancel_and_save_inside_app(
    client: TestClient, *, from_home: bool
) -> None:
    """Home and direct edit links should resolve to a prefixed return page."""
    product_id = _create_product_through_api(client, "Spinach")
    prefix = "/frozen-vault"
    edit_path = f"{prefix}/web/inventory/{product_id}/edit"
    return_path = f"{prefix}/" if from_home else f"{prefix}/web/inventory"

    with TestClient(client.app, root_path=prefix, follow_redirects=False) as prefixed_client:
        params = {}
        if from_home:
            home = prefixed_client.get(f"{prefix}/")
            assert f'href="{edit_path}?return_to={return_path}"' in home.text
            params["return_to"] = return_path

        edit = prefixed_client.get(edit_path, params=params)
        assert f'name="return_to" value="{return_path}"' in edit.text
        links = re.findall(
            rf'<a\s[^>]*href="{re.escape(return_path)}"[^>]*>(.*?)</a>', edit.text, re.DOTALL
        )
        assert any("<span>Back</span>" in link for link in links)
        assert any("<span>Cancel</span>" in link for link in links)

        saved = prefixed_client.post(
            f"{prefix}/web/inventory/{product_id}",
            data=_html_form_payload(product_name="Spinach", **params),
        )

    assert saved.status_code == httpx.codes.SEE_OTHER
    location = urlparse(saved.headers["location"])
    assert location.path == return_path
    assert parse_qs(location.query)["flash"] == ["Product updated successfully"]


def test_web_pages_render_meta_descriptions(client: TestClient) -> None:
    """Full web pages should expose concise descriptions for crawlers and previews."""
    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert (
        '<meta name="description" content="Search, filter, and manage your FrozenVault fridge '
        'inventory.">' in response.text
    )


def test_home_page_shows_urgent_items_outside_recent_preview(client: TestClient) -> None:
    """The dashboard urgent list should not be limited to the newest products."""
    product_id = _create_product_through_api(client, "Old urgent cream")
    with SessionLocal.begin() as session:
        product = session.get(Product, product_id)
        assert product is not None
        product.creation_date = datetime.now(tz=config.brussels_tz) - timedelta(days=89)

    for index in range(5):
        _create_product_through_api(client, f"New fresh item {index}")

    response = client.get("/")

    assert response.status_code == httpx.codes.OK
    assert "Old urgent cream" in response.text


def test_create_product_expiring_today_is_not_immediately_expired(client: TestClient) -> None:
    """Date-only web expiry should be treated as valid for the selected calendar day."""
    today = datetime.now(tz=config.brussels_tz).strftime("%d/%m/%Y")

    response = client.post(
        "/web/inventory", data=_html_form_payload(product_name="Today Milk", expiry_date_date=today)
    )

    assert response.status_code == httpx.codes.OK
    assert "Today Milk" in response.text
    assert "Product created successfully" in response.text
    assert "inventory-status-badge expired" not in response.text


def test_inventory_page_renders_mobile_controls(client: TestClient) -> None:
    """The dedicated inventory page should expose the table controls and add action."""
    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert 'id="inventory-controls"' in response.text
    assert "Add product" in response.text
    assert "Inventory" in response.text
    assert "Tools" in response.text


def test_inventory_serves_filter_script_locally_and_renders_native_apply(
    client: TestClient,
) -> None:
    """Keep filtering available without an internet connection to a CDN."""
    with TestClient(client.app, root_path="/frozen-vault") as prefixed_client:
        page = prefixed_client.get("/frozen-vault/web/inventory")
        script_path = "/frozen-vault/static/vendor/htmx-2.0.4.min.js"
        script = prefixed_client.get(script_path)

    assert f'<script src="{script_path}" defer></script>' in page.text
    assert "<div data-native-inventory-submit>" in page.text
    assert 'type="submit">Apply filters</button>' in page.text
    assert script.status_code == httpx.codes.OK


def test_inventory_history_restores_without_a_full_page_reload(client: TestClient) -> None:
    """Keep transient feedback outside the inventory history swap."""
    page = client.get("/web/inventory")

    assert 'hx-history="false"' in page.text
    assert '"refreshOnHistoryMiss": true' not in page.text
    assert 'class="app-frame" hx-history-elt' in page.text
    assert page.text.index("data-inventory-history") < page.text.index("hx-history-elt")


def test_inventory_search_enables_product_name_autocomplete(client: TestClient) -> None:
    """The inventory search should use the shared product-name autocomplete."""
    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert 'name="q"' in response.text
    assert "data-product-name-autocomplete" in response.text
    assert 'data-autocomplete-url="/inventory/search-names"' in response.text
    assert 'aria-autocomplete="list"' in response.text
    assert 'class="product-name-suggestions" role="listbox" hidden' in response.text
    assert 'product-name-selected"' in response.text


def test_inventory_mobile_cards_are_clickable_and_swipe_deletable(client: TestClient) -> None:
    """Mobile inventory cards should expose edit-on-card and swipe delete affordances."""
    product_id = _create_product_through_api(client, "Blueberries")

    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert 'class="product-card-swipe" data-swipe-card' in response.text
    assert "data-swipe-surface" in response.text
    assert f"/web/inventory/{product_id}/edit?return_to=" in response.text
    assert 'aria-label="Edit Blueberries"' in response.text
    assert 'class="danger-button swipe-delete-button"' in response.text
    assert 'tabindex="-1"' in response.text
    assert "Tap to edit" not in response.text
    assert "inventory-table" not in response.text


def test_inventory_cards_render_desktop_edit_and_delete_actions(client: TestClient) -> None:
    """Desktop inventory cards should expose conventional edit and delete actions."""
    product_id = _create_product_through_api(client, "Blueberries")

    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert 'class="card-actions utility-actions desktop-card-actions"' in response.text
    assert f'href="/web/inventory/{product_id}/edit?return_to=' in response.text
    assert 'class="danger-button desktop-delete-button"' in response.text


def test_inventory_filters_push_state_to_url_and_keep_filter_links(client: TestClient) -> None:
    """HTMX filters should produce shareable URLs and urgency links should preserve filters."""
    response = client.get(
        "/web/inventory",
        params={"q": "milk", "product_type": ProductTypeEnum.DAIRY.value, "sort": "name_asc"},
    )

    assert response.status_code == httpx.codes.OK
    assert "hx-push-url" in response.text
    assert "q=milk" in response.text
    assert 'role="tablist"' not in response.text


@pytest.mark.parametrize("route", ["/web/inventory", "/web/inventory/soon"])
def test_same_filter_refresh_does_not_push_duplicate_history(
    client: TestClient, route: str
) -> None:
    """Refresh identical filters without adding an extra Back step."""
    prefix = "/frozen-vault"
    path = f"{prefix}{route}"
    headers = {
        "HX-Request": "true",
        "HX-Current-URL": f"http://testserver{path}?limit=10&q=blue%20cheese",
    }
    with TestClient(client.app, root_path=prefix) as prefixed_client:
        same = prefixed_client.get(path, params={"q": "blue cheese", "limit": 10}, headers=headers)
        changed = prefixed_client.get(path, params={"q": "cheddar", "limit": 10}, headers=headers)

    assert same.status_code == changed.status_code == httpx.codes.OK
    assert same.headers["HX-Push-Url"] == "false"
    assert "HX-Push-Url" not in changed.headers


@pytest.mark.parametrize("unit", [ProductUnitEnum.PIECES, ProductUnitEnum.BOXES])
def test_counted_card_updates_in_steps_and_keeps_one(
    client: TestClient, unit: ProductUnitEnum
) -> None:
    """Return the confirmed count and prevent removing the last unit."""
    product_id = _create_product_through_api(client, "Berries", quantity=2, unit=unit.value)
    path = f"/web/inventory/{product_id}/quantity"
    widget_id = f"product-quantity-{product_id}"

    inventory = client.get("/web/inventory")
    assert f'id="{widget_id}"' in inventory.text
    incremented = client.post(path, params={"fragment": 1}, data={"delta": "1"})
    assert incremented.status_code == httpx.codes.OK
    assert f"3 {unit.value}" in incremented.text
    assert "<!DOCTYPE html>" not in incremented.text

    client.post(path, params={"fragment": 1}, data={"delta": "-1"})
    decremented = client.post(path, params={"fragment": 1}, data={"delta": "-1"})
    assert decremented.status_code == httpx.codes.OK
    assert f"1 {'piece' if unit == ProductUnitEnum.PIECES else 'box'}" in decremented.text
    assert 'name="delta" value="-1" disabled' in decremented.text
    rejected = client.post(path, params={"fragment": 1}, data={"delta": "-1"})
    assert rejected.status_code == httpx.codes.CONFLICT
    assert "Use Delete to remove the last unit" in rejected.text
    assert client.get(path).headers["cache-control"] == "no-store"
    assert client.get("/inventory/list").json()["products"][0]["quantity"] == 1


def test_quick_quantity_rejects_non_counted_products_and_invalid_steps(client: TestClient) -> None:
    """Apply the same safeguards to requests made directly to the endpoint."""
    produce = _create_product_through_api(
        client, "Fruit", quantity=100, unit=ProductUnitEnum.GRAM.value
    )
    counted = _create_product_through_api(client, "Eggs", unit=ProductUnitEnum.PIECES.value)
    inventory = client.get("/web/inventory")
    assert f'id="product-quantity-{produce}"' not in inventory.text
    unsupported = client.post(
        f"/web/inventory/{produce}/quantity", params={"fragment": 1}, data={"delta": "1"}
    )
    invalid = client.post(
        f"/web/inventory/{counted}/quantity", params={"fragment": 1}, data={"delta": "2"}
    )
    assert unsupported.status_code == httpx.codes.CONFLICT
    assert invalid.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert {
        product["id"]: product["quantity"]
        for product in client.get("/inventory/list").json()["products"]
    } == {produce: 100, counted: 1}


def test_quick_quantity_submits_natively_in_the_prefixed_app(client: TestClient) -> None:
    """Submit without JavaScript and keep the filtered return view."""
    product_id = _create_product_through_api(client, "Peas", unit=ProductUnitEnum.BOXES.value)
    prefix = "/frozen-vault"
    path = f"{prefix}/web/inventory/{product_id}/quantity"
    return_to = f"{prefix}/web/inventory?q=peas&limit=20"
    with TestClient(client.app, root_path=prefix, follow_redirects=False) as prefixed_client:
        page = prefixed_client.get(return_to)
        assert f'action="{path}"' in page.text
        response = prefixed_client.post(path, data={"delta": "1", "return_to": return_to})
    assert response.status_code == httpx.codes.SEE_OTHER
    assert response.headers["location"].startswith(f"{return_to}&flash=")
    assert client.get("/inventory/list").json()["products"][0]["quantity"] == 2


def test_concurrent_quantity_decrements_stop_at_one(client: TestClient) -> None:
    """Two tabs cannot both withdraw the last remaining removable unit."""
    product_id = _create_product_through_api(client, "Frozen peas", quantity=2)
    path = f"/web/inventory/{product_id}/quantity"

    def subtract(_: int) -> int:
        return client.post(path, params={"fragment": 1}, data={"delta": "-1"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(subtract, range(2)))

    assert sorted(statuses) == [httpx.codes.OK, httpx.codes.CONFLICT]
    assert client.get("/inventory/list").json()["products"][0]["quantity"] == 1


@pytest.mark.parametrize(
    ("method", "suffix"), [("GET", "/edit"), ("POST", ""), ("POST", "/delete")]
)
def test_missing_product_web_route_keeps_inventory_navigation(
    client: TestClient, method: str, suffix: str
) -> None:
    """An obsolete product link should return HTML and keep the filtered return path."""
    prefix = "/frozen-vault"
    return_to = f"{prefix}/web/inventory?q=blue+cheese"
    with TestClient(client.app, root_path=prefix) as prefixed_client:
        path = f"{prefix}/web/inventory/1234{suffix}"
        if method == "GET":
            response = prefixed_client.get(path, params={"return_to": return_to})
        else:
            response = prefixed_client.post(path, data={"return_to": return_to})

    assert response.status_code == httpx.codes.NOT_FOUND
    assert response.headers["content-type"].startswith("text/html")
    assert "Product no longer available" in response.text
    assert f'href="{return_to}"' in response.text
    assert "Return to inventory" in response.text


@pytest.mark.parametrize("path", ["/web/inventory", "/web/inventory/list"])
def test_inventory_filters_by_vendor_expiry_and_location(client: TestClient, path: str) -> None:
    """Include both expiry boundaries and intersect the selected storage location."""
    day_before = (datetime.now(tz=config.brussels_tz) + timedelta(days=4)).replace(
        hour=23, minute=59, second=59, microsecond=999999
    )
    start = (day_before + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = day_before + timedelta(days=2)
    _create_product_through_api(client, "RangeStart", expiry_date=start)
    _create_product_through_api(client, "RangeEnd", expiry_date=end)
    _create_product_through_api(client, "BeforeRange", expiry_date=day_before)
    _create_product_through_api(client, "AfterRange", expiry_date=end + timedelta(microseconds=1))
    _create_product_through_api(
        client, "OtherLocation", ProductLocationEnum.SMALL_FREEZER.value, expiry_date=start
    )

    response = client.get(
        path,
        params={
            "expiry_from": start.date().isoformat(),
            "expiry_to": end.date().isoformat(),
            "product_location": ProductLocationEnum.REFRIGERATOR.value,
        },
    )

    assert response.status_code == httpx.codes.OK
    assert "2 items" in response.text
    assert "RangeStart" in response.text
    assert "RangeEnd" in response.text
    assert "BeforeRange" not in response.text
    assert "AfterRange" not in response.text
    assert "OtherLocation" not in response.text


def test_inventory_one_sided_expiry_filter_survives_navigation(client: TestClient) -> None:
    """Keep the end date in urgency and pagination links and count only matching items."""
    boundary = datetime.now(tz=config.brussels_tz) + timedelta(days=5)
    for index in range(11):
        _create_product_through_api(client, f"Matching {index}", expiry_date=boundary)
    _create_product_through_api(client, "Later", expiry_date=boundary + timedelta(days=1))
    expiry_to = boundary.date().isoformat()

    response = client.get("/web/inventory", params={"expiry_to": expiry_to})

    assert response.status_code == httpx.codes.OK
    assert "11 items" in response.text
    assert "Later" not in response.text
    html = unescape(response.text)
    soon_queries = re.findall(r'href="/web/inventory/soon\?([^"]+)', html)
    more_link = re.search(r'class="[^"]*load-more-button"\s+href="/web/inventory\?([^"]+)', html)
    assert any(parse_qs(query).get("expiry_to") == [expiry_to] for query in soon_queries)
    assert more_link is not None
    more_query = parse_qs(more_link[1])
    assert more_query["expiry_to"] == [expiry_to]
    assert more_query["limit"] == ["20"]


@pytest.mark.parametrize("expiry_from", ["2026-12-10", "invalid"])
def test_inventory_shows_inline_error_for_invalid_expiry_range(
    client: TestClient, expiry_from: str
) -> None:
    """Explain malformed and reversed ranges on the inventory page."""
    response = client.get(
        "/web/inventory", params={"expiry_from": expiry_from, "expiry_to": "2026-12-09"}
    )

    assert response.status_code == httpx.codes.OK
    assert "Vendor expiry filter was not applied." in response.text


def test_inventory_date_only_filter_has_a_filtered_empty_state(client: TestClient) -> None:
    """Distinguish a range with no matches from an empty inventory."""
    response = client.get("/web/inventory", params={"expiry_to": "2020-01-01"})

    assert response.status_code == httpx.codes.OK
    assert "No products match these filters." in response.text
    assert "Reset view" in response.text


def test_bottom_navigation_marks_current_page_for_assistive_tech(client: TestClient) -> None:
    """Active bottom navigation link should expose page state semantically."""
    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert 'aria-current="page"' in response.text


@pytest.mark.parametrize("path", ["/web/inventory", "/web/inventory/list"])
def test_inventory_search_filters_approximate_names(client: TestClient, path: str) -> None:
    """The page and the live list should both find remembered parts of a French name."""
    _create_product_through_api(client, "Crème dessert brûlée")
    _create_product_through_api(client, "Crème vanille")

    response = client.get(path, params={"q": "brulee creme"})

    assert response.status_code == httpx.codes.OK
    assert "Crème dessert brûlée" in response.text
    assert "Crème vanille" not in response.text


@pytest.mark.parametrize("path", ["/web/inventory", "/web/inventory/list"])
def test_inventory_search_ranks_matches_across_expiry_groups(client: TestClient, path: str) -> None:
    """Keep relevance ahead of recency and expiry grouping while searching."""
    _create_product_through_api(client, "Filet de dinde")
    weaker_id = _create_product_through_api(client, "Filet minute de dinde")
    with SessionLocal.begin() as session:
        weaker = session.get(Product, weaker_id)
        assert weaker is not None
        weaker.creation_date = datetime.now(tz=config.brussels_tz) - timedelta(days=365)

    exact = "<h3>Filet de dinde</h3>"
    weaker_match = "<h3>Filet minute de dinde</h3>"
    search = client.get(path, params={"q": "filet de dinde"})
    assert search.status_code == httpx.codes.OK
    assert search.text.index(exact) < search.text.index(weaker_match)
    assert "inventory-status-badge expired" in search.text

    browsing = client.get(path, params={"q": ""})
    assert browsing.status_code == httpx.codes.OK
    assert browsing.text.index(weaker_match) < browsing.text.index(exact)


def test_inventory_search_filters_before_pagination(client: TestClient) -> None:
    """Keep the filtered count, sort order, and search parameters when loading more."""
    location = ProductLocationEnum.BIG_FREEZER.value
    _create_product_through_api(client, "Filet de dinde", location)
    for index in reversed(range(11)):
        _create_product_through_api(client, f"Filet minute {index:02} de dinde", location)
    _create_product_through_api(client, "Filet minute AA de dinde")
    _create_product_through_api(client, "Filet minute de poulet", location)

    filters = {"q": "filet de dinde", "product_location": location, "sort": "name_desc"}
    response = client.get("/web/inventory", params=filters)

    assert response.status_code == httpx.codes.OK
    assert "12 items" in response.text
    assert "Filet minute AA de dinde" not in response.text
    assert "Filet minute de poulet" not in response.text
    assert "Filet minute 00 de dinde" not in response.text
    first_page = [
        "<h3>Filet de dinde</h3>",
        *(f"<h3>Filet minute {index:02} de dinde</h3>" for index in range(10, 1, -1)),
    ]
    positions = [response.text.index(name) for name in first_page]
    assert positions == sorted(positions)

    more_link = re.search(
        r'class="[^"]*load-more-button"\s+href="(/web/inventory\?[^"]+)', unescape(response.text)
    )
    assert more_link is not None
    assert parse_qs(urlparse(more_link[1]).query) == {
        "q": [filters["q"]],
        "product_location": [location],
        "sort": [filters["sort"]],
        "urgency": ["all"],
        "limit": ["20"],
    }

    expanded = client.get(more_link[1])
    assert expanded.status_code == httpx.codes.OK
    assert "12 items" in expanded.text
    all_names = [
        *first_page,
        "<h3>Filet minute 01 de dinde</h3>",
        "<h3>Filet minute 00 de dinde</h3>",
    ]
    positions = [expanded.text.index(name) for name in all_names]
    assert positions == sorted(positions)
    assert "Load more" not in expanded.text


def test_inventory_list_fragment_renders_load_more_when_needed(client: TestClient) -> None:
    """The list fragment should render a load-more button when not all rows are shown."""
    for index in range(11):
        _create_product_through_api(client, f"Item {index}")

    response = client.get("/web/inventory/list")

    assert response.status_code == httpx.codes.OK
    assert "Load more" in response.text


def test_inventory_soon_page_renders_urgency_screen(client: TestClient) -> None:
    """The urgency route should render the dedicated soon screen shell."""
    response = client.get("/web/inventory/soon")

    assert response.status_code == httpx.codes.OK
    assert "Expiring soon" in response.text
    assert "Clear the urgent queue." in response.text
    assert "Focus on expired products and items that should be used" in response.text


def test_inventory_soon_page_uses_quality_date_for_refrigerator(client: TestClient) -> None:
    """A near vendor expiry should not make a newly refrigerated product urgent."""
    payload = {
        "product_name": "Fresh fruit",
        "description": "Recently stored",
        "quantity": 1,
        "unit": ProductUnitEnum.BOXES.value,
        "expiry_date": (datetime.now(tz=config.brussels_tz) + timedelta(days=1)).isoformat(),
        "product_location": ProductLocationEnum.REFRIGERATOR.value,
        "product_type": ProductTypeEnum.FRUIT.value,
    }
    create_response = client.post("/inventory/create", json=payload)
    assert create_response.status_code == httpx.codes.CREATED

    response = client.get("/web/inventory/soon")

    assert response.status_code == httpx.codes.OK
    assert "Fresh fruit" not in response.text


def test_more_page_renders_utility_screen(client: TestClient) -> None:
    """The Tools destination should keep runtime and API links visible."""
    response = client.get("/web/more")

    assert response.status_code == httpx.codes.OK
    assert "Runtime and API" in response.text
    assert "Developer tools" in response.text
    assert "Runtime status" in response.text
    assert 'href="/web/more/deployment"' in response.text
    assert "API documentation" in response.text
    assert 'href="/docs"' in response.text
    assert 'aria-label="Tools and developer links"' in response.text
    assert "Runtime index" not in response.text
    assert "Open JSON status" not in response.text


def test_deployment_status_page_renders_values(
    monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> None:
    """The runtime status tool should show deployment values after opening it."""
    monkeypatch.setenv("IMAGE_REF", "ghcr.io/rchretien/frozen-vault:latest")
    monkeypatch.setenv("IMAGE_DIGEST", "ghcr.io/rchretien/frozen-vault@sha256:test")
    monkeypatch.setenv("DEPLOYED_AT", "2026-06-14T12:00:00Z")

    response = client.get("/web/more/deployment")

    assert response.status_code == httpx.codes.OK
    assert "Runtime index" in response.text
    assert "Image" in response.text
    assert "ghcr.io/rchretien/frozen-vault:latest" in response.text
    assert "ghcr.io/rchretien/frozen-vault@sha256:test" in response.text
    assert "14/06/2026 14:00" in response.text
    assert 'href="/utils/deployment"' in response.text
    assert 'href="/web/more"' in response.text


def test_new_product_page_renders_form(client: TestClient) -> None:
    """The add-product page should render the shared product form."""
    today = datetime.now(tz=config.brussels_tz).strftime("%d/%m/%Y")
    response = client.get("/web/inventory/new")

    assert response.status_code == httpx.codes.OK
    assert "<h1>Add product</h1>" in response.text
    assert "Add item details, quantity, expiry, and storage." in response.text
    assert "Create product" in response.text
    assert 'name="product_name"' in response.text
    assert "data-product-name-autocomplete" in response.text
    assert "data-infer-product-type" in response.text
    assert "data-product-type-inference-status" in response.text
    assert 'data-autocomplete-url="/inventory/search-names"' in response.text
    assert 'aria-autocomplete="list"' in response.text
    assert 'class="product-name-suggestions" role="listbox" hidden' in response.text
    assert f'name="expiry_date_date" type="text" id="vendor-expiry-date" value="{today}"' in (
        response.text
    )
    assert 'type="date" aria-label="Choose vendor expiry date"' in response.text
    assert '<option value="big freezer" selected>' in response.text
    assert 'value="haddock 🐟"' in response.text
    assert "DD/MM/YYYY" in response.text
    assert 'type="time"' not in response.text
    assert '<option value="preparations 🍲" >Preparation 🍲</option>' in response.text
    assert ">box(es)</option>" in response.text
    assert ">bottle(s)</option>" in response.text
    assert ">piece(s)</option>" in response.text
    assert '<option value="meat 🥩" selected>meat 🥩</option>' in response.text
    for product_type in (
        "pork 🐖",
        "chicken 🍗",
        "turkey 🦃",
        "beef 🥩",
        "salmon trout 🐟",
        "saithe 🐟",
        "nile perch 🐟",
        "salmon 🐟",
        "redfish 🐟",
        "whiting 🐟",
    ):
        assert f'value="{product_type}"' in response.text


def test_create_product_page_creates_product_and_shows_flash(client: TestClient) -> None:
    """Submitting the add form should create a product and redirect back home."""
    response = client.post("/web/inventory", data=_html_form_payload(product_name="Ricotta"))

    assert response.status_code == httpx.codes.OK
    assert "Product created successfully" in response.text
    assert "Ricotta" in response.text
    assert "Open inventory" in response.text


def test_retrying_add_does_not_create_or_restore_a_product(client: TestClient) -> None:
    """A completed submission must remain a replay even after the product is deleted."""
    action = "/web/inventory"
    payload = _html_form_payload(
        product_name="Ricotta", submission_id="bbd3814c-9ceb-4118-a7bd-25c2a748085b"
    )
    assert client.post(action, data=payload).status_code == httpx.codes.OK
    replay = client.post(action, data=payload)

    products = client.get("/inventory/list").json()["products"]
    assert len(products) == 1
    assert "This add was already processed" in replay.text
    product_id = products[0]["id"]
    assert client.post(f"{action}/{product_id}/delete").status_code == httpx.codes.OK
    assert client.post(action, data=payload).status_code == httpx.codes.OK
    assert client.get("/inventory/list").json()["products"] == []

    payload["submission_id"] = "bfd8083b-a676-4e26-a6a9-ae560edb5c77"
    assert client.post(action, data=payload).status_code == httpx.codes.OK
    assert len(client.get("/inventory/list").json()["products"]) == 1


def test_retrying_an_add_with_changes_keeps_the_draft_and_links_to_the_saved_product(
    client: TestClient,
) -> None:
    """A changed retry should not be mistaken for confirmation of those changes."""
    action = "/web/inventory"
    payload = _html_form_payload(submission_id="bbd3814c-9ceb-4118-a7bd-25c2a748085b", quantity="1")
    assert client.post(action, data=payload).status_code == httpx.codes.OK
    before = client.get("/inventory/list").json()["products"]
    product_id = before[0]["id"]

    conflict = client.post(action, data={**payload, "quantity": "5", "show_confirmation": "true"})

    assert conflict.status_code == httpx.codes.CONFLICT
    assert "Your changes weren’t saved" in conflict.text
    assert re.search(r'<input name="quantity"[^>]* value="5"', conflict.text)
    assert f'href="{action}/{product_id}/edit?' in conflict.text
    assert client.get("/inventory/list").json()["products"] == before

    assert client.post(f"{action}/{product_id}/delete").status_code == httpx.codes.OK
    other_id = _create_product_through_api(client, "Different product")
    conflict = client.post(action, data={**payload, "quantity": "5"})
    assert conflict.status_code == httpx.codes.CONFLICT
    assert "The original product is no longer available" in conflict.text
    assert f'href="{action}/{other_id}/edit?' not in conflict.text


def test_concurrent_retries_complete_one_add(client: TestClient) -> None:
    """Concurrent submissions with the same form ID are confirmed once."""
    data = _html_form_payload(submission_id="bbd3814c-9ceb-4118-a7bd-25c2a748085b")

    def submit(_: int) -> str:
        response = client.post("/web/inventory", data=data, follow_redirects=False)
        assert response.status_code == httpx.codes.SEE_OTHER
        return parse_qs(urlparse(response.headers["location"]).query)["flash"][0]

    with ThreadPoolExecutor(max_workers=6) as pool:
        messages = list(pool.map(submit, range(6)))

    assert messages.count("Product created successfully") == 1
    assert len(client.get("/inventory/list").json()["products"]) == 1


def test_add_form_keeps_its_submission_id_after_validation(client: TestClient) -> None:
    """A correction can reuse its form ID; a newly opened form gets a new one."""

    def submission_id(document: str) -> str:
        match = re.search(r'name="submission_id" value="([^"]+)"', document)
        assert match is not None
        return match.group(1)

    action = "/web/inventory"
    key = submission_id(client.get(f"{action}/new").text)
    assert submission_id(client.get(f"{action}/new").text) != key
    rejected = client.post(action, data=_html_form_payload(submission_id=key, product_name=""))
    assert submission_id(rejected.text) == key
    saved = client.post(action, data=_html_form_payload(submission_id=key))
    assert "Product created successfully" in saved.text


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        ("create", "Product created successfully"),
        ("update", "Product updated successfully"),
        ("delete", "Product deleted successfully"),
    ],
)
def test_mutation_can_confirm_before_loading_return_page(
    client: TestClient, operation: str, message: str
) -> None:
    """Reply with a confirmation after the write, before the next page is requested."""
    action = "/web/inventory"
    if operation != "create":
        product_id = _create_product_through_api(client, "Old name")
        action += f"/{product_id}"
    if operation == "delete":
        action += "/delete"
    return_to = "/frozen-vault/web/inventory?q=Ricotta"
    payload = _html_form_payload(
        product_name="Ricotta", return_to=return_to, show_confirmation="true"
    )

    with TestClient(
        client.app, root_path="/frozen-vault", follow_redirects=False
    ) as prefixed_client:
        response = prefixed_client.post(action, data=payload)

    assert response.status_code == httpx.codes.OK
    assert response.headers["cache-control"] == "no-store"
    assert f'<p role="status">{message}</p>' in response.text
    assert f"{return_to}&amp;flash=" in response.text
    products = client.get("/inventory/list").json()["products"]
    assert [product["product_name"] for product in products] == (
        [] if operation == "delete" else ["Ricotta"]
    )


def test_create_product_page_preserves_prefixed_home_flash(client: TestClient) -> None:
    """Creation should return to the app root when deployed below a URL prefix."""
    with TestClient(
        client.app, root_path="/frozen-vault", follow_redirects=False
    ) as prefixed_client:
        form_response = prefixed_client.get("/web/inventory/new")
        assert 'name="return_to" value="/frozen-vault/"' in form_response.text
        icon_path = "/frozen-vault/static/imgs/favicon.png"
        assert f'rel="icon" type="image/png" href="{icon_path}"' in form_response.text
        assert prefixed_client.get(icon_path).headers["content-type"] == "image/png"

        response = prefixed_client.post(
            "/web/inventory", data=_html_form_payload(product_name="Chili con carne")
        )

    assert response.status_code == httpx.codes.SEE_OTHER
    location = urlparse(response.headers["location"])
    assert location.path == "/frozen-vault/"
    assert parse_qs(location.query) == {
        "flash": ["Product created successfully"],
        "flash_level": ["success"],
    }


def test_create_product_page_allows_empty_description(client: TestClient) -> None:
    """Description should be optional in the web form."""
    response = client.post(
        "/web/inventory", data=_html_form_payload(product_name="Ricotta", description="")
    )

    assert response.status_code == httpx.codes.OK
    assert "Product created successfully" in response.text
    assert "Ricotta" in response.text


def test_inventory_page_uses_user_facing_units_and_dates(client: TestClient) -> None:
    """The inventory page should show human-readable units and date-only expiry values."""
    expiry_date = datetime.now(tz=config.brussels_tz) + timedelta(days=5)
    _create_product_through_api(client, "Ricotta", quantity=2, expiry_date=expiry_date)
    (product,) = client.get("/inventory/list").json()["products"]
    quality_date = datetime.fromisoformat(product["best_quality_until"])

    response = client.get("/web/inventory")

    assert response.status_code == httpx.codes.OK
    assert "2 boxes" in response.text
    assert "ProductUnitEnum" not in response.text
    assert "Vendor expiry" in response.text
    assert "Best quality until" in response.text
    assert f">{expiry_date:%d/%m/%Y}</time>" in response.text
    assert f">{quality_date:%d/%m/%Y}</time>" in response.text


def test_pieces_are_saved_and_counted_separately(client: TestClient) -> None:
    """Pieces should round-trip and appear in analytics with quantity-aware labels."""
    _create_product_through_api(client, "Apple", unit="pieces")
    _create_product_through_api(client, "apple", unit="pieces", quantity=3)

    assert "1 piece" in client.get("/web/inventory").text
    assert "3 pieces" in client.get("/web/inventory").text
    analytics = client.get("/web/analytics").text
    assert '<dt class="metric-label">Pieces</dt>' in analytics
    assert "<dd>4</dd>" in analytics
    assert "4 pieces" in analytics
    assert "0 bottles" not in analytics


def test_create_product_with_earlier_expiry_requires_confirmation(client: TestClient) -> None:
    """A valid earlier date should be stored only after confirming that date."""
    payload = _html_form_payload(expiry_date_date="03/04/2024")
    warning = client.post("/web/inventory", data=payload)

    assert "Create anyway" in warning.text
    assert 'value="03/04/2024"' in warning.text
    assert 'value="Greek Yogurt"' in warning.text
    assert client.get("/inventory/list").json()["products"] == []

    changed = client.post(
        "/web/inventory",
        data={**payload, "expiry_date_date": "02/04/2024", "confirm_expiry_date": "03/04/2024"},
    )
    assert "Create anyway" in changed.text
    assert client.get("/inventory/list").json()["products"] == []

    saved = client.post("/web/inventory", data={**payload, "confirm_expiry_date": "03/04/2024"})
    assert "Product created successfully" in saved.text
    (product,) = client.get("/inventory/list").json()["products"]
    assert product["expiry_date"].startswith("2024-04-03T23:59:59")


def test_create_product_rejects_invalid_calendar_date(client: TestClient) -> None:
    """Confirmation cannot bypass real calendar validation."""
    response = client.post(
        "/web/inventory",
        data=_html_form_payload(expiry_date_date="31/02/2024", confirm_expiry_date="31/02/2024"),
    )

    assert "Enter a valid date in DD/MM/YYYY format." in response.text
    assert "Create anyway" not in response.text
    assert client.get("/inventory/list").json()["products"] == []


def test_create_product_page_rerenders_errors(client: TestClient) -> None:
    """Invalid form data should rerender the add page with inline validation errors."""
    response = client.post("/web/inventory", data=_html_form_payload(quantity="0"))

    assert response.status_code == httpx.codes.OK
    assert "Something needs attention" in response.text
    assert (
        "Product could not be saved. Check the highlighted fields and try again." in response.text
    )
    assert "greater than or equal to 1" in response.text
    assert "Create product" in response.text
    assert 'aria-invalid="true"' in response.text
    assert "field-error-quantity" in response.text
    assert re.search(r'<input[^>]*name="analyze_label"[^>]*>', response.text)
    assert not re.search(r'<input[^>]*name="analyze_label"[^>]*\bchecked\b', response.text)


def test_flash_and_results_regions_are_announced(client: TestClient) -> None:
    """Flash feedback and refreshed result fragments should be exposed as live regions."""
    create_response = client.post("/web/inventory", data=_html_form_payload(product_name="Ricotta"))
    list_response = client.get("/web/inventory/list")

    assert create_response.status_code == httpx.codes.OK
    assert 'class="flash flash-success" role="status"' in create_response.text
    assert list_response.status_code == httpx.codes.OK
    assert 'id="inventory-results"' in list_response.text
    assert 'aria-live="polite"' in list_response.text


def test_create_product_page_handles_missing_expiry_field(client: TestClient) -> None:
    """Missing form fields should rerender the page instead of returning a JSON 422."""
    payload = _html_form_payload()
    payload.pop("expiry_date_date")

    response = client.post("/web/inventory", data=payload)

    assert response.status_code == httpx.codes.OK
    assert "Something needs attention" in response.text
    assert (
        "Product could not be saved. Check the highlighted fields and try again." in response.text
    )
    assert "Field required" in response.text
    assert "Create product" in response.text


def test_edit_product_page_renders_existing_values(client: TestClient) -> None:
    """Editing an existing product should prefill the form fields."""
    product_id = _create_product_through_api(client, "Blueberries")

    response = client.get(f"/web/inventory/{product_id}/edit")

    assert response.status_code == httpx.codes.OK
    assert "Edit Blueberries" in response.text
    assert 'value="Blueberries"' in response.text
    assert "data-product-name-autocomplete" in response.text
    assert "data-infer-product-type" not in response.text
    assert 'class="product-name-suggestions" role="listbox" hidden' in response.text
    assert 'name="expiry_date_date" type="text"' in response.text
    assert 'aria-label="Choose vendor expiry date"' not in response.text
    assert "readonly" in response.text
    assert 'type="time"' not in response.text


def test_update_product_page_persists_changes(client: TestClient) -> None:
    """Submitting the edit form should update the product and return home with a flash."""
    product_id = _create_product_through_api(client, "Cottage Cheese")
    response = client.post(
        f"/web/inventory/{product_id}",
        data=_html_form_payload(product_name="Skyr", description="Icelandic dairy"),
    )

    assert response.status_code == httpx.codes.OK
    assert "Product updated successfully" in response.text
    assert "Skyr" in response.text
    assert "Cottage Cheese" not in response.text


def test_update_product_page_ignores_vendor_expiry_change(client: TestClient) -> None:
    """HTML updates should preserve the vendor expiry stored at creation."""
    product_id = _create_product_through_api(client, "Frozen berries")
    original_expiry = client.get("/inventory/list").json()["products"][0]["expiry_date"]
    payload = _html_form_payload(
        product_name="Frozen berries",
        expiry_date=(datetime.now(tz=config.brussels_tz) + timedelta(days=90)).isoformat(),
        expiry_date_date=(datetime.now(tz=config.brussels_tz) + timedelta(days=90)).strftime(
            "%d/%m/%Y"
        ),
    )

    response = client.post(f"/web/inventory/{product_id}", data=payload)

    assert response.status_code == httpx.codes.OK
    assert client.get("/inventory/list").json()["products"][0]["expiry_date"] == original_expiry


def test_delete_product_page_removes_product(client: TestClient) -> None:
    """Deleting from the HTML UI should remove the product and redirect home."""
    product_id = _create_product_through_api(client, "Parsley")

    response = client.post(f"/web/inventory/{product_id}/delete")

    assert response.status_code == httpx.codes.OK
    assert "Product deleted successfully" in response.text
    assert "Parsley" not in response.text


@pytest.mark.parametrize("root_path", ["", "/frozen-vault"])
@pytest.mark.parametrize(
    ("urgency", "page_path"), [("all", "/web/inventory"), ("expired", "/web/inventory/soon")]
)
def test_delete_from_refreshed_inventory_returns_full_page(
    client: TestClient, root_path: str, urgency: str, page_path: str
) -> None:
    """Deleting from a refreshed list should retain its filters and return a full page."""
    product_id = _create_product_through_api(client, "Parsley")
    with SessionLocal.begin() as session:
        product = session.get(Product, product_id)
        assert product is not None
        product.creation_date = datetime.now(tz=config.brussels_tz) - timedelta(days=365)

    filters = {
        "q": "Pars",
        "product_type": ProductTypeEnum.FRUIT.value,
        "product_location": ProductLocationEnum.REFRIGERATOR.value,
        "urgency": urgency,
        "sort": "name_asc",
        "limit": "20",
    }
    with TestClient(client.app, root_path=root_path, follow_redirects=False) as web_client:
        fragment = web_client.get(f"{root_path}/web/inventory/list", params=filters)
        assert fragment.status_code == httpx.codes.OK
        forms = re.findall(
            r'<form action="([^"]+/delete)"[^>]*>\s*'
            r'<input type="hidden" name="return_to" value="([^"]+)">',
            fragment.text,
        )
        mobile_form, desktop_form = forms
        assert mobile_form == desktop_form
        action, return_to = mobile_form
        response = web_client.post(action, data={"return_to": unescape(return_to)})

        assert response.status_code == httpx.codes.SEE_OTHER
        location = urlparse(response.headers["location"])
        assert location.path == f"{root_path}{page_path}"
        query = parse_qs(location.query)
        for key, value in filters.items():
            assert query[key] == [value]

        page = web_client.get(response.headers["location"])
        assert page.status_code == httpx.codes.OK
        assert 'id="inventory-controls"' in page.text
        assert f'href="{root_path}/static/css/app.css?' in page.text
        assert "Product deleted successfully" in page.text
        assert "Parsley" not in page.text


@pytest.fixture
def photo_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep uploaded photos outside the project's working directory."""
    directory = tmp_path / "photos"
    monkeypatch.setattr(config, "product_photo_dir", directory)
    return directory


def _photo_upload(image_format: str = "JPEG") -> tuple[str, bytes, str]:
    """Create a phone-style photo with an orientation tag."""
    with Image.new("RGB", (2000, 1000), "blue") as image, BytesIO() as data:
        image.getexif()[274] = 6
        if image_format == "HEIF":
            from_pillow(image).save(data)
            return "camera.heic", data.getvalue(), "image/heic"

        image.save(data, format="JPEG", exif=image.getexif())
        return "camera.jpg", data.getvalue(), "image/jpeg"


def test_retrying_an_add_with_a_different_photo_does_not_replace_the_saved_photo(
    client: TestClient, photo_directory: Path
) -> None:
    """A replacement upload is a changed retry, even if the form fields match."""
    data = _html_form_payload(submission_id="bbd3814c-9ceb-4118-a7bd-25c2a748085b")
    action = "/web/inventory"
    original = _photo_upload()
    assert client.post(action, data=data, files={"product_photo": original}).status_code == (
        httpx.codes.OK
    )
    saved_file = next(photo_directory.glob("*.jpg"))
    saved_photo = saved_file.read_bytes()

    replay = client.post(action, data=data, files={"product_photo": original})
    assert "This add was already processed" in replay.text
    with Image.new("RGB", (10, 10), "green") as image, BytesIO() as alternate:
        image.save(alternate, format="JPEG")
        conflict = client.post(
            action,
            data=data,
            files={"product_photo": (original[0], alternate.getvalue(), original[2])},
        )

    assert conflict.status_code == httpx.codes.CONFLICT
    assert "The photo from this retry wasn’t saved" in conflict.text
    assert list(photo_directory.glob("*.jpg")) == [saved_file]
    assert saved_file.read_bytes() == saved_photo


def test_search_by_photo_can_delete_only_the_selected_freezer_match(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Search with a label name and retain the selected freezer after deleting a match."""
    monkeypatch.setattr(config, "gemini_api_key", SecretStr("test-key"))
    label = ProductLabelExtraction(product_name="Filet de dinde", quantity_grams=500)
    monkeypatch.setattr(inventory_web_routes, "extract_product_label", lambda **_: label)
    freezer = ProductLocationEnum.SMALL_FREEZER.value
    selected_id = _create_product_through_api(client, "Filet de dinde", freezer)
    other_id = _create_product_through_api(
        client, "Filet de dinde", ProductLocationEnum.BIG_FREEZER.value
    )
    prefix = "/frozen-vault"
    inventory = f"{prefix}/web/inventory"
    preview = f"{inventory}/analyze-label"
    with TestClient(client.app, root_path=prefix, follow_redirects=False) as web_client:
        page = web_client.get(inventory, params={"product_location": freezer})
        assert "Search by photo" in page.text
        assert f'data-label-analysis-url="{preview}"' in page.text

        analysis = web_client.post(preview, files={"photo": _photo_upload()})
        assert analysis.status_code == httpx.codes.OK
        filters = {"q": analysis.json()["product_name"], "product_location": freezer}
        results = web_client.get(inventory, params=filters)
        delete_url = f"{inventory}/{selected_id}/delete"
        assert f'action="{inventory}/{other_id}/delete"' not in results.text
        delete_form = re.search(
            rf'<form action="{delete_url}"[^>]+>\s*<input[^>]+name="return_to" value="([^"]+)"',
            results.text,
        )
        assert delete_form is not None
        deleted = web_client.post(delete_url, data={"return_to": unescape(delete_form[1])})
        assert deleted.status_code == httpx.codes.SEE_OTHER
        redirect = urlparse(deleted.headers["location"])
        assert redirect.path == inventory
        redirect_params = parse_qs(redirect.query)
        assert redirect_params["q"] == [filters["q"]]
        assert redirect_params["product_location"] == [freezer]
        remaining = web_client.get("/inventory/list").json()["products"]
        assert [product["id"] for product in remaining] == [other_id]


@pytest.mark.parametrize(
    "label",
    [
        ProductLabelExtraction(
            product_name="Steaks hachés pur bœuf",
            product_type=ProductTypeEnum.BEEF,
            quantity_grams=800,
            expiry_date=date(2011, 4, 26),
        ),
        ProductLabelExtraction(product_name="Steaks hachés pur bœuf"),
        ProductLabelExtraction(),
    ],
    ids=["complete-label", "partial-label", "no-label"],
)
def test_preview_product_label(
    client: TestClient,
    photo_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: ProductLabelExtraction,
) -> None:
    """Preview French label suggestions without creating a product or storing an image."""
    monkeypatch.setattr(config, "gemini_api_key", SecretStr("test-key"))

    def extract(
        *, image_bytes: bytes, mime_type: str, api_key: str, model: str
    ) -> ProductLabelExtraction:
        assert mime_type == "image/jpeg"
        assert model == "gemini-4-hydrogen"
        with Image.open(BytesIO(image_bytes)) as image:
            assert image.height > image.width
            assert not image.getexif()
        return label

    monkeypatch.setattr(inventory_web_routes, "extract_product_label", extract)
    prefix = "/frozen-vault"
    url = f"{prefix}/web/inventory/analyze-label"
    with TestClient(client.app, root_path=prefix, follow_redirects=False) as web_client:
        page = web_client.get(f"{prefix}/web/inventory/new")
        response = web_client.post(
            url, files={"photo": _photo_upload()}, headers={"Origin": "http://testserver"}
        )

    assert response.status_code == httpx.codes.OK
    assert response.json() == label.model_dump(mode="json")
    assert f'data-label-analysis-url="{url}"' in page.text
    assert re.search(r'<input[^>]*name="analyze_label"[^>]*\bchecked\b', page.text)
    assert "test-key" not in page.text
    assert client.get("/inventory/list").json()["total"] == 0
    assert not photo_directory.exists()


@pytest.mark.parametrize(
    ("request_options", "status"),
    [
        ((None, "http://testserver", None), httpx.codes.SERVICE_UNAVAILABLE),
        (("test-key", "http://other-site", None), httpx.codes.FORBIDDEN),
        (("test-key", "http://testserver", b"not an image"), httpx.codes.BAD_REQUEST),
        (("test-key", "http://testserver", None), httpx.codes.SERVICE_UNAVAILABLE),
    ],
    ids=["unconfigured", "cross-origin", "invalid-image", "provider-timeout"],
)
def test_preview_product_label_handles_errors(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    request_options: tuple[str | None, str, bytes | None],
    status: int,
) -> None:
    """Only valid, configured same-origin requests reach the provider."""
    key, origin, image = request_options
    monkeypatch.setattr(config, "gemini_api_key", SecretStr(key) if key else None)
    calls = []
    provider_error = "internal provider error"

    def timeout(**kwargs: str | bytes) -> ProductLabelExtraction:
        calls.append(kwargs)
        raise httpx.ReadTimeout(provider_error)

    monkeypatch.setattr(inventory_web_routes, "extract_product_label", timeout)
    response = client.post(
        "/web/inventory/analyze-label",
        headers={"Origin": origin},
        files={"photo": _photo_upload() if image is None else ("image.jpg", image, "image/jpeg")},
    )

    assert response.status_code == status
    assert bool(calls) is (key is not None and origin == "http://testserver" and image is None)
    assert provider_error not in response.text


@pytest.mark.parametrize(
    ("photo_field", "image_format", "delete_via_api"),
    [("camera_photo", "JPEG", False), ("product_photo", "HEIF", True)],
)
def test_product_photo_is_saved_shown_and_removed(
    client: TestClient,
    photo_directory: Path,
    photo_field: str,
    image_format: str,
    *,
    delete_via_api: bool,
) -> None:
    """Camera and gallery photos share the same storage, display, and cleanup."""
    prefix = "/frozen-vault"
    with TestClient(client.app, root_path=prefix, follow_redirects=False) as web_client:
        response = web_client.post(
            f"{prefix}/web/inventory",
            data=_html_form_payload(),
            files={photo_field: _photo_upload(image_format)},
        )
        assert response.status_code == httpx.codes.SEE_OTHER
        (product,) = web_client.get(f"{prefix}/inventory/list").json()["products"]
        product_id = product["id"]
        photo_path = photo_directory / product["image_location"]
        assert list(photo_directory.iterdir()) == [photo_path]

        photo_url = f"{prefix}/web/inventory/{product_id}/photo"
        edit = web_client.get(f"{prefix}/web/inventory/{product_id}/edit")
        assert f'src="{photo_url}"' in edit.text
        photo = web_client.get(photo_url)
        assert photo.status_code == httpx.codes.OK
        assert photo.headers["content-type"] == "image/jpeg"
        assert photo.content == photo_path.read_bytes()
        with Image.open(BytesIO(photo.content)) as saved:
            assert max(saved.size) == max(PHOTO_SIZE)
            assert not saved.getexif()
            if image_format == "JPEG":
                assert saved.height > saved.width

        updated = web_client.post(
            f"{prefix}/web/inventory/{product_id}", data=_html_form_payload(product_name="Skyr")
        )
        assert updated.status_code == httpx.codes.SEE_OTHER
        assert web_client.get(photo_url).content == photo.content

        if delete_via_api:
            result = web_client.delete(
                f"{prefix}/inventory/delete", params={"product_id": product_id}
            )
            assert result.status_code == httpx.codes.NO_CONTENT
        else:
            result = web_client.post(f"{prefix}/web/inventory/{product_id}/delete")
            assert result.status_code == httpx.codes.SEE_OTHER

        assert not photo_path.exists()
        assert web_client.get(photo_url).status_code == httpx.codes.NOT_FOUND


def test_creation_accepts_only_one_photo(client: TestClient, photo_directory: Path) -> None:
    """Submitting both photo sources preserves form values and saves nothing."""
    upload = _photo_upload()
    response = client.post(
        "/web/inventory",
        data=_html_form_payload(product_name="Frozen peas"),
        files={"camera_photo": upload, "product_photo": upload},
    )

    assert "Choose or take one photo." in response.text
    assert 'value="Frozen peas"' in response.text
    assert client.get("/inventory/list").json()["total"] == 0
    assert not photo_directory.exists()


@pytest.mark.parametrize(
    ("upload", "message"),
    [
        (b"not an image", "Choose a valid JPEG, PNG, WebP or HEIC photo."),
        (b"0" * (10 * 1024 * 1024 + 1), "Choose a photo no larger than 10 MB."),
    ],
    ids=["invalid-image", "too-large"],
)
def test_invalid_product_photo_keeps_form_data(
    client: TestClient, photo_directory: Path, upload: bytes, message: str
) -> None:
    """Invalid uploads must not create a product or a file."""
    response = client.post(
        "/web/inventory",
        data=_html_form_payload(product_name="Frozen peas"),
        files={"product_photo": ("photo.jpg", upload, "image/jpeg")},
    )

    assert response.status_code == httpx.codes.OK
    assert message in response.text
    assert 'value="Frozen peas"' in response.text
    assert "choose the photo again" in response.text
    assert client.get("/inventory/list").json()["total"] == 0
    assert not list(photo_directory.glob("*.jpg"))


def test_multipart_creation_without_photo(client: TestClient, photo_directory: Path) -> None:
    """The create form accepts an empty file input."""
    response = client.post(
        "/web/inventory",
        data=_html_form_payload(),
        files={"product_photo": ("", b"", "application/octet-stream")},
    )

    assert "Product created successfully" in response.text
    assert not photo_directory.exists()


def test_expiry_confirmation_does_not_save_unconfirmed_photo(
    client: TestClient, photo_directory: Path
) -> None:
    """A date confirmation round trip must not leave an unattached file."""
    response = client.post(
        "/web/inventory",
        data=_html_form_payload(expiry_date_date="03/04/2024"),
        files={"product_photo": _photo_upload()},
    )

    assert "Create anyway" in response.text
    assert "choose the photo again" in response.text
    assert client.get("/inventory/list").json()["total"] == 0
    assert not photo_directory.exists()


def test_photo_pixel_limit_checked_before_saving(client: TestClient, photo_directory: Path) -> None:
    """A highly compressed image can exceed the pixel limit within the byte limit."""
    with Image.new("1", (5001, 5000)) as image, BytesIO() as data:
        image.save(data, format="PNG")
        response = client.post(
            "/web/inventory",
            data=_html_form_payload(),
            files={"product_photo": ("large.png", data.getvalue(), "image/png")},
        )

    assert "Choose a photo no larger than 25 megapixels." in response.text
    assert not photo_directory.exists()


@pytest.mark.parametrize("image_location", [None, "file_path", "product-" + "0" * 32 + ".jpg"])
def test_missing_product_photo_does_not_break_edit_page(
    client: TestClient, photo_directory: Path, image_location: str | None
) -> None:
    """Legacy rows and missing files must still render the product screen."""
    product_id = _create_product_through_api(client, "Frozen peas")
    with SessionLocal.begin() as session:
        product = session.get(Product, product_id)
        assert product is not None
        product.image_location = image_location

    edit = client.get(f"/web/inventory/{product_id}/edit")
    assert edit.status_code == httpx.codes.OK
    assert 'class="product-photo"' not in edit.text
    assert client.get(f"/web/inventory/{product_id}/photo").status_code == httpx.codes.NOT_FOUND
    assert not photo_directory.exists()


def test_product_photo_is_removed_when_create_rolls_back(
    client: TestClient, photo_directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed commit must not leave the new photo behind."""
    message = "Simulated database commit failure"

    def fail_commit(_session: Session) -> None:
        raise SQLAlchemyError(message)

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", fail_commit)
        with pytest.raises(SQLAlchemyError, match=message):
            client.post(
                "/web/inventory",
                data=_html_form_payload(),
                files={"product_photo": _photo_upload()},
            )

    assert client.get("/inventory/list").json()["total"] == 0
    assert not list(photo_directory.glob("*.jpg"))
