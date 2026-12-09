"""An Own brand: the shop's own label, whose Variants need no barcode."""

from __future__ import annotations

import pytest

from store_backend.catalog.models import VariantProfile
from store_backend.catalog.tests.test_google_feed import items
from store_backend.catalog.tests.test_google_feed import make_product
from store_backend.services import catalog
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

BRANDS = "/api/admin/brands"
FEED_LIST = "/api/admin/google-feed"


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def red():
    return catalog.create_colour("Kırmızı", "#FF0000")


def listed(api):
    return {row["id"]: row for row in api.get(FEED_LIST).json()["products"]}


def own_brand_of(api, brand_id):
    return {b["id"]: b["own_brand"] for b in api.get(BRANDS).json()}[brand_id]


def test_staff_mark_a_brand_as_own_and_clear_it(staff_api):
    brand = staff_api.post(BRANDS, {"name": "Auraa"}).json()
    url = f"{BRANDS}/{brand['id']}"
    assert own_brand_of(staff_api, brand["id"]) is False

    assert staff_api.patch(url, {"own_brand": True}).json()["own_brand"] is True
    assert own_brand_of(staff_api, brand["id"]) is True

    assert staff_api.patch(url, {"own_brand": False}).json()["own_brand"] is False
    assert own_brand_of(staff_api, brand["id"]) is False


def test_a_brand_can_be_created_as_own(staff_api):
    brand = staff_api.post(BRANDS, {"name": "Auraa", "own_brand": True}).json()
    assert brand["own_brand"] is True
    assert own_brand_of(staff_api, brand["id"]) is True


def test_variants_without_a_barcode_are_named_and_stay_in_the_feed(
    staff_api,
    client,
    red,
):
    product, (small, medium) = make_product(variants=[(red, "S", 1), (red, "M", 1)])
    VariantProfile.objects.filter(product=small).update(barcode="4006381333931")

    row = listed(staff_api)[product.pk]

    assert row["flags"] == [
        {"code": "missing_barcode", "skus": [medium.variant_profile.sku]},
    ]
    assert row["left_out"] is False
    assert len(items(client)) == 2  # noqa: PLR2004


def test_an_own_brand_is_not_flagged_for_a_missing_barcode(staff_api, red):
    brand = catalog.create_brand("Auraa", own_brand=True)
    make_product(variants=[(red, "M", 1)], brand=brand)
    assert listed(staff_api) == {}


def test_a_product_with_no_brand_is_not_asked_for_barcodes(staff_api, red):
    product, _ = make_product(variants=[(red, "M", 1)], brand=None)
    row = listed(staff_api)[product.pk]
    assert row["reasons"] == ["no_brand"]
    assert row["flags"] == []
