"""Each Variant on the product page has a link that opens the page with it chosen."""

from __future__ import annotations

import pytest
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import Option
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.services import catalog
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

URL = "/api/store/products"


def published(title, klass, variants):
    product = catalog.create_product(
        title=title,
        product_class=ProductClass.objects.get(name=klass),
        category=catalog.create_category(f"Kat {title}"),
        shelf_price="100.00",
    )
    made = {}
    for colour, size in variants:
        made[(colour.pk, size)] = catalog.create_variant(
            product,
            colour=colour,
            size=size,
            stock=3,
        )
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    return product, made


def paths(client, slug):
    variants = client.get(f"{URL}/{slug}").json()["variants"]
    return {(v["colour"]["id"], v["size"]): v["path"] for v in variants}


def link(slug, *pairs):
    """`/urun/<slug>?o<Option id>=<value id>` for each (Option name, value name)."""
    query = "&".join(
        f"o{option.pk}={option.values.get(name=value).pk}"
        for option, value in (
            (Option.objects.get(name=name), value) for name, value in pairs
        )
    )
    return f"/urun/{slug}?{query}"


def test_a_variant_links_to_its_product_page_with_a_value_of_every_option(client):
    black = catalog.create_colour("Siyah", "#000000")
    red = catalog.create_colour("Kırmızı", "#FF0000")
    published("Elbise", "Giyim", [(black, "M"), (red, "L")])
    assert paths(client, "elbise") == {
        (black.pk, "M"): link("elbise", ("Renk", "Siyah"), ("Beden", "M")),
        (red.pk, "L"): link("elbise", ("Renk", "Kırmızı"), ("Beden", "L")),
    }


def test_a_class_with_only_a_colour_links_by_colour_alone(client):
    black = catalog.create_colour("Siyah", "#000000")
    published("Çanta", "Aksesuar", [(black, "Tek Ebat")])
    assert paths(client, "canta")[(black.pk, "Tek Ebat")] == link(
        "canta",
        ("Renk", "Siyah"),
    )


def test_the_link_follows_a_renamed_slug_and_ignores_the_sku(client, api_for):
    black = catalog.create_colour("Siyah", "#000000")
    product, made = published("Elbise", "Giyim", [(black, "M")])
    before = paths(client, "elbise")[(black.pk, "M")]

    catalog.update_variant(
        staff_member("Staff"),
        made[(black.pk, "M")],
        sku="BASKA-SKU-1",
    )
    assert paths(client, "elbise")[(black.pk, "M")] == before

    catalog.rename_slug(product, "yeni-elbise")
    assert paths(client, "yeni-elbise")[(black.pk, "M")] == link(
        "yeni-elbise",
        ("Renk", "Siyah"),
        ("Beden", "M"),
    )
