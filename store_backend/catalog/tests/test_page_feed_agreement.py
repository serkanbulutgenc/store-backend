"""The product page's data (which its structured data is built from) agrees with the
Google feed: the same identifiers, the same group and the same prices."""

from __future__ import annotations

import pytest

from store_backend.catalog.models import VariantProfile
from store_backend.catalog.tests.test_google_feed import campaign
from store_backend.catalog.tests.test_google_feed import items
from store_backend.catalog.tests.test_google_feed import make_product
from store_backend.services import catalog

pytestmark = pytest.mark.django_db

URL = "/api/store/products"


def page(client, product):
    return client.get(f"{URL}/{product.profile.slug}").json()


def feed_by_path(client, settings):
    origin = settings.STOREFRONT_URL.rstrip("/")
    return {e["link"].removeprefix(origin): e for e in items(client)}


def test_the_page_names_the_feed_group_of_the_product(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(variants=[(red, "M", 1)])
    assert page(client, product)["feed_group_id"] == items(client)[0]["item_group_id"]


@pytest.mark.parametrize(
    "barcode",
    [
        None,
        "4006381333931",  # sent
        "10012345678902",  # sent
        "4006381333930",  # wrong check digit
        "20123451",  # an in-shop GTIN-8, which the feed does not send
        "2000000000008",  # a prefix Google rejects
    ],
)
def test_a_variants_gtin_is_what_the_feed_sends(client, settings, barcode):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, (variant,) = make_product(variants=[(red, "M", 1)])
    VariantProfile.objects.filter(product=variant).update(barcode=barcode)
    (shown,) = page(client, product)["variants"]
    sent = feed_by_path(client, settings)[shown["path"]].get("gtin")
    assert shown["gtin"] == sent
    assert (shown["gtin"] is None) == (sent is None)


def test_variant_prices_are_the_feeds(client, settings):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, (_, dear) = make_product(
        variants=[(red, "M", 1), (red, "L", 1)],
        shelf_price="100.00",
    )
    VariantProfile.objects.filter(product=dear).update(price_override="120.00")
    entries = feed_by_path(client, settings)
    for variant in page(client, product)["variants"]:
        assert f"{variant['price']} TRY" == entries[variant["path"]]["price"]
        assert "sale_price" not in entries[variant["path"]]


def test_under_a_campaign_the_page_price_is_the_feeds_sale_price(client, settings):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(
        variants=[(red, "M", 1), (red, "L", 1)],
        shelf_price="199.90",
    )
    campaign(20, product)
    entries = feed_by_path(client, settings)
    for variant in page(client, product)["variants"]:
        entry = entries[variant["path"]]
        assert f"{variant['price']} TRY" == entry["sale_price"]
        assert f"{variant['shelf_price']} TRY" == entry["price"]


def test_the_page_names_every_colour_the_feed_links_to(client, settings):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    black = catalog.create_colour("Siyah", "#000000")
    product, _ = make_product(variants=[(red, "M", 0), (black, "M", 1)])
    shown = page(client, product)
    named = {c["id"]: c for c in shown["colours"]}
    entries = feed_by_path(client, settings)
    for variant in shown["variants"]:
        colour = named[variant["colour"]["id"]]
        sold_out = entries[variant["path"]]["availability"] == "out_of_stock"
        assert colour["sold_out"] == sold_out
    assert {c["name"] for c in named.values()} == {"Kırmızı", "Siyah"}
