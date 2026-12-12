"""A colour made on the Options screen has no row in the old Colour table.

Its Variants leave the old `colour` column empty, so a payload that still read
`variant_profile.colour.name` crashed: the basket, the Owner's home widgets and the
low-stock digest (store-infra#355). Each says the colour from the Option values now.
"""

from __future__ import annotations

from http import HTTPStatus

import pytest
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.messaging.models import Message
from store_backend.services import catalog
from store_backend.services import catalog_views
from store_backend.services import home
from store_backend.services import options
from store_backend.services import stock
from store_backend.shop.tests.conftest import Guest
from store_backend.shop.tests.test_checkout import LINES

pytestmark = pytest.mark.django_db


@pytest.fixture
def bare():
    """A Giyim Product with one Lacivert / M Variant and no Colour row behind it."""
    giyim = ProductClass.objects.get(name="Giyim")
    options.sync_class(giyim)
    renk = Option.objects.get(name="Renk")
    lacivert = OptionValue.objects.create(
        option=renk,
        name="Lacivert",
        code="LCV",
        hex_code="#000080",
    )
    beden = ClassOption.objects.get(product_class=giyim, option__name="Beden").option
    product = catalog.create_product(
        title="Elbise",
        product_class=giyim,
        category=catalog.create_category("Giyim"),
        shelf_price="100.00",
        low_stock_threshold=10,
    )
    variant = catalog.create_variant_from_values(
        product,
        value_ids=[lacivert.pk, beden.values.get(name="M").pk],
        stock=2,
    )
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    assert variant.variant_profile.colour is None
    return variant


def test_the_basket_names_the_colour_from_the_option_value(bare):
    response = Guest().post(LINES, {"variant_id": bare.pk})

    assert response.status_code == HTTPStatus.OK
    line = response.json()["lines"][0]
    assert line["colour"] == {"name": "Lacivert", "hex_code": "#000080"}
    assert [o["value"] for o in line["options"]] == ["Lacivert", "M"]


def test_the_owner_home_low_stock_row_says_the_colour(bare):
    row = home.low_stock()["rows"][0]

    assert row["colour"] == "Lacivert"
    assert row["variant_id"] == bare.pk


def test_the_low_stock_digest_and_list_survive_a_colour_without_a_row(bare, owner):
    stock.send_low_stock_digest()

    assert "Lacivert" in Message.objects.get(template="low_stock_digest").body_text
    assert catalog_views.low_stock_dict(stock.low_stock_variants().first())[
        "colour"
    ] == ("Lacivert")
