# ruff: noqa: PLR2004
"""The product page reads Options: pickers, links, Size guide (store-infra#348)."""

from __future__ import annotations

from urllib.parse import parse_qs
from urllib.parse import urlsplit

import pytest

from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.tests.test_storefront_api import URL
from store_backend.catalog.tests.test_storefront_api import Shop

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop():
    return Shop()


def page(client, slug):
    response = client.get(f"{URL}/{slug}")
    assert response.status_code == 200, response.content
    return response.json()


def test_the_page_lists_the_options_of_the_class_in_order(client, shop):
    shop.product(
        "Elbise",
        [(shop.red, "M", 3), (shop.black, "M", 0), (shop.black, "L", 2)],
    )

    options = page(client, "elbise")["options"]

    assert [o["name"] for o in options] == ["Renk", "Beden"]
    renk, beden = options
    assert (renk["meaning"], renk["changes_photos"]) == ("colour", True)
    assert (beden["meaning"], beden["changes_photos"]) == ("size", False)
    # Only the values this Product's Variants use, in the Option's own order (new
    # colours go last).
    assert [(v["name"], v["hex_code"]) for v in renk["values"]] == [
        ("Siyah", "#000000"),
        ("Kırmızı", "#FF0000"),
    ]
    assert [v["name"] for v in beden["values"]] == ["M", "L"]
    # Only a colour-meaning Option has swatches.
    assert all(v["hex_code"] is None for v in beden["values"])


def link_params(variant):
    parts = urlsplit(variant["path"])
    return parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}


def test_each_variant_names_its_value_of_every_option_and_links_to_them(client, shop):
    shop.product("Elbise", [(shop.red, "M", 3), (shop.black, "L", 2)])

    data = page(client, "elbise")
    renk, beden = data["options"]
    by_name = {
        v["name"]: v["id"] for option in data["options"] for v in option["values"]
    }

    for variant in data["variants"]:
        colour, size = variant["colour"]["name"], variant["size"]
        assert variant["option_value_ids"] == [by_name[colour], by_name[size]]
        path, params = link_params(variant)
        assert path == "/urun/elbise"
        # One parameter per Option; `option=` already means Attribute choices.
        assert params == {
            f"o{renk['id']}": str(by_name[colour]),
            f"o{beden['id']}": str(by_name[size]),
        }


def test_a_class_without_a_size_option_has_neither_guide_nor_fit_note(client, shop):
    shop.product("Elbise", [(shop.red, "M", 3)])
    shop.product("Eşarp", [(shop.red, "Tek Ebat", 3)], klass="Aksesuar")
    for title in ("Elbise", "Eşarp"):
        ProductProfile.objects.filter(product__title=title).update(
            size_guide="| Beden |",
            fit_note="Dar kalıp",
        )

    dress = page(client, "elbise")
    scarf = page(client, "esarp")

    assert (dress["has_size_guide"], dress["fit_note"]) == (True, "Dar kalıp")
    assert [o["name"] for o in scarf["options"]] == ["Renk"]
    assert (scarf["has_size_guide"], scarf["fit_note"]) == (False, "")
    assert client.get(f"{URL}/esarp/size-guide").status_code == 404


def test_photos_say_which_value_of_the_photo_option_they_belong_to(client, shop):
    product = shop.product("Elbise", [(shop.red, "M", 3), (shop.black, "L", 2)])
    for colour in (shop.red, None):
        ProductPhoto.objects.create(
            product=product,
            colour=colour,
            original="a.jpg",
            width=1,
            height=1,
            status=ProductPhoto.Status.READY,
        )

    data = page(client, "elbise")

    red = next(v for v in data["options"][0]["values"] if v["name"] == "Kırmızı")
    assert [p["option_value_id"] for p in data["photos"]] == [red["id"], None]


def test_a_value_is_sold_out_only_when_every_variant_with_it_is(client, shop):
    shop.product(
        "Elbise",
        [(shop.red, "M", 3), (shop.black, "M", 0), (shop.black, "S", 0)],
    )

    renk, beden = page(client, "elbise")["options"]

    assert {v["name"]: v["sold_out"] for v in renk["values"]} == {
        "Kırmızı": False,
        "Siyah": True,
    }
    assert {v["name"]: v["sold_out"] for v in beden["values"]} == {
        "M": False,
        "S": True,
    }
