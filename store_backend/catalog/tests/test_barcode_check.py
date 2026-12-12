"""A Variant says whether its barcode is a valid GTIN; an invalid one still saves."""

from __future__ import annotations

from http import HTTPStatus

import pytest
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.sizes import SizeScheme
from store_backend.services import catalog
from store_backend.services import options
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

BASE = "/api/admin"
VALID = "4006381333931"
WRONG_DIGIT = "4006381333932"


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def product():
    return catalog.create_product(
        title="Elbise",
        product_class=ProductClass.objects.get(name="Giyim"),
        category=catalog.create_category("Giyim"),
        shelf_price="199.90",
    )


@pytest.fixture
def colour():
    return catalog.create_colour("Siyah", "#000000")


def size_id(size):
    return options.size_value(options.size_option(SizeScheme.LETTERS), size).pk


def add(api, product, colour, size, **extra):
    options.sync_class(product.product_class)  # a new store has no class Options yet
    return api.post(
        f"{BASE}/products/{product.pk}/variants",
        {"value_ids": [options.colour_value(colour).pk, size_id(size)], **extra},
    )


def test_a_variant_reports_whether_its_barcode_is_a_valid_gtin(
    staff_api,
    product,
    colour,
):
    flags = {}
    for size, barcode in [
        ("S", VALID),
        ("M", WRONG_DIGIT),
        ("L", "ICERI-1"),
        ("XL", None),
    ]:
        extra = {} if barcode is None else {"barcode": barcode}
        response = add(staff_api, product, colour, size, **extra)
        assert response.status_code == HTTPStatus.CREATED
        flags[size] = response.json()["barcode_is_valid_gtin"]
    assert flags == {"S": True, "M": False, "L": False, "XL": None}


def test_editing_a_barcode_updates_the_flag_and_saves_an_invalid_one(
    staff_api,
    product,
    colour,
):
    variant = add(staff_api, product, colour, "M", barcode=WRONG_DIGIT).json()
    url = f"{BASE}/variants/{variant['id']}"

    fixed = staff_api.client.patch(
        url,
        {"barcode": VALID},
        content_type="application/json",
        headers=staff_api.headers,
    )
    assert fixed.json()["barcode_is_valid_gtin"] is True

    in_shop = staff_api.client.patch(
        url,
        {"barcode": "RAF-12"},
        content_type="application/json",
        headers=staff_api.headers,
    )
    assert in_shop.status_code == HTTPStatus.OK
    assert (in_shop.json()["barcode"], in_shop.json()["barcode_is_valid_gtin"]) == (
        "RAF-12",
        False,
    )

    cleared = staff_api.client.patch(
        url,
        {"barcode": None},
        content_type="application/json",
        headers=staff_api.headers,
    )
    assert cleared.json()["barcode_is_valid_gtin"] is None


def test_the_product_response_carries_the_flag_and_uniqueness_is_unchanged(
    staff_api,
    product,
    colour,
):
    add(staff_api, product, colour, "M", barcode=WRONG_DIGIT)
    variants = staff_api.get(f"{BASE}/products/{product.pk}").json()["variants"]
    assert [v["barcode_is_valid_gtin"] for v in variants] == [False]
    again = add(staff_api, product, colour, "L", barcode=WRONG_DIGIT)
    assert again.status_code == HTTPStatus.CONFLICT
