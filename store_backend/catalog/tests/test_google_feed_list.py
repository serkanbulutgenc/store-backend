"""Keeping a Product out of Google, and the Dashboard list of what is left out or
flagged and why (it reads the same rules the feed does)."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import VariantProfile
from store_backend.catalog.tests.test_google_feed import items
from store_backend.catalog.tests.test_google_feed import make_product
from store_backend.services import catalog
from store_backend.staff.tests.conftest import Api
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

PRODUCTS = "/api/admin/products"
LIST = "/api/admin/google-feed"


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def red():
    return catalog.create_colour("Kırmızı", "#FF0000")


def listed(api):
    return {row["id"]: row for row in api.get(LIST).json()["products"]}


# --- the switch ---------------------------------------------------------------


def test_staff_switches_a_product_out_of_google_and_back(staff_api, client, red):
    product, _ = make_product(variants=[(red, "M", 1)])
    url = f"{PRODUCTS}/{product.pk}"

    response = staff_api.patch(url, {"keep_out_of_google": True})
    assert response.status_code == HTTPStatus.OK
    assert response.json()["keep_out_of_google"] is True
    assert items(client) == []

    staff_api.patch(url, {"keep_out_of_google": False})
    assert staff_api.get(url).json()["keep_out_of_google"] is False
    assert len(items(client)) == 1


def test_a_product_starts_in_google(staff_api, red):
    product, _ = make_product(variants=[(red, "M", 1)])
    assert (
        staff_api.get(f"{PRODUCTS}/{product.pk}").json()["keep_out_of_google"] is False
    )


# --- the list -----------------------------------------------------------------


def test_the_list_gives_the_feed_address(staff_api, settings):
    settings.STOREFRONT_URL = "https://aura.example/"
    body = staff_api.get(LIST).json()
    assert body["feed_url"] == "https://aura.example/feeds/google.xml"
    assert body["products"] == []


def test_a_left_out_product_is_listed_with_every_reason(staff_api, red):
    product, _ = make_product(
        variants=[(red, "M", 1)],
        brand=None,
        description="",
        gender=None,
    )
    ProductProfile.objects.filter(product=product).update(keep_out_of_google=True)
    row = listed(staff_api)[product.pk]
    assert row["title"] == product.title
    assert row["left_out"] is True
    assert row["reasons"] == ["kept_out", "no_brand", "no_description", "no_gender"]


def test_a_complete_product_and_a_draft_are_not_listed(staff_api, red):
    own = catalog.create_brand("Kendi Marka", own_brand=True)
    make_product("Tam", [(red, "M", 1)], brand=own)
    draft, _ = make_product("Taslak", [(red, "L", 1)], brand=None)
    ProductProfile.objects.filter(product=draft).update(status=ProductStatus.DRAFT)
    assert listed(staff_api) == {}


def barcode_row(staff_api, red, barcode):
    product, (variant,) = make_product(variants=[(red, "M", 1)])
    VariantProfile.objects.filter(product=variant).update(barcode=barcode)
    return product, variant, listed(staff_api).get(product.pk)


def test_an_invalid_barcode_is_a_flag_and_the_product_stays_in_the_feed(
    staff_api,
    client,
    red,
):
    _, variant, row = barcode_row(staff_api, red, "4006381333930")
    assert row["left_out"] is False
    assert row["reasons"] == []
    assert row["flags"] == [
        {"code": "invalid_barcode", "skus": [variant.variant_profile.sku]},
    ]
    assert len(items(client)) == 1


def test_a_valid_barcode_google_does_not_take_is_flagged_as_not_sent(staff_api, red):
    _, variant, row = barcode_row(staff_api, red, "20123451")
    assert row["flags"] == [
        {"code": "barcode_not_sent", "skus": [variant.variant_profile.sku]},
    ]


def test_a_good_barcode_raises_no_flag(staff_api, red):
    assert barcode_row(staff_api, red, "4006381333931")[2] is None


def test_a_photo_under_500_pixels_is_flagged(staff_api, red):
    own = catalog.create_brand("Kendi Marka", own_brand=True)
    product, _ = make_product(variants=[(red, "M", 1)], brand=own)
    ProductPhoto.objects.filter(product=product).update(width=400, height=1000)
    assert listed(staff_api)[product.pk]["flags"] == [
        {"code": "small_image", "skus": []},
    ]


def test_a_flagged_product_that_is_also_left_out_shows_both(staff_api, red):
    product, (variant,) = make_product(variants=[(red, "M", 1)], brand=None)
    VariantProfile.objects.filter(product=variant).update(barcode="123")
    row = listed(staff_api)[product.pk]
    assert row["reasons"] == ["no_brand"]
    assert [f["code"] for f in row["flags"]] == ["invalid_barcode"]


# --- who may ---------------------------------------------------------------


def test_the_list_needs_a_signed_in_staff_member():
    assert Api().get(LIST).status_code in (
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.FORBIDDEN,
    )
