"""Listing filters are one per Option (store-infra#349)."""

from __future__ import annotations

import pytest

from store_backend.catalog.models import OptionValue
from store_backend.catalog.tests.test_storefront_api import Shop
from store_backend.catalog.tests.test_storefront_api import get
from store_backend.catalog.tests.test_storefront_api import titles

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop():
    return Shop()


def value_id(option: str, name: str) -> int:
    return OptionValue.objects.get(option__name=option, name=name).pk


def option_facets(data):
    return {o["name"]: o for o in data["facets"]["variant_options"]}


def value_counts(facet):
    return {v["name"]: v["count"] for v in facet["values"]}


def test_one_variant_must_satisfy_every_chosen_option(client, shop):
    shop.product("Karışık", [(shop.black, "M", 2), (shop.red, "L", 2)])
    shop.product("Siyah L", [(shop.black, "L", 2)])
    black, large = value_id("Renk", "Siyah"), value_id("Beden", "L")

    both = get(client, option_value=[black, large])

    assert titles(both) == ["Siyah L"]
    assert sorted(titles(get(client, option_value=[black]))) == ["Karışık", "Siyah L"]


def test_values_of_one_option_widen_the_choice(client, shop):
    shop.product("Siyah", [(shop.black, "M", 2)])
    shop.product("Kırmızı", [(shop.red, "M", 2)])
    shop.product("Mavi", [(shop.blue, "M", 2)])

    data = get(
        client,
        option_value=[value_id("Renk", "Siyah"), value_id("Renk", "Kırmızı")],
    )

    assert sorted(titles(data)) == ["Kırmızı", "Siyah"]


def test_a_chosen_value_ignores_variants_out_of_stock(client, shop):
    shop.product("Biten siyah", [(shop.black, "M", 0), (shop.red, "M", 3)])

    assert titles(get(client, option_value=[value_id("Renk", "Siyah")])) == []


def test_every_option_the_results_use_is_a_facet_with_swatches_for_colour(
    client,
    shop,
):
    shop.product("P1", [(shop.black, "M", 1), (shop.red, "L", 1)])
    shop.product("P2", [(shop.black, "M", 1), (shop.black, "L", 1)])

    facets = option_facets(get(client))

    assert list(facets) == ["Renk", "Beden"]
    assert facets["Renk"]["meaning"] == "colour"
    assert value_counts(facets["Renk"]) == {"Siyah": 2, "Kırmızı": 1}
    assert value_counts(facets["Beden"]) == {"M": 2, "L": 2}
    swatches = {v["name"]: v["hex_code"] for v in facets["Renk"]["values"]}
    assert swatches == {"Siyah": "#000000", "Kırmızı": "#FF0000"}
    assert all(v["hex_code"] is None for v in facets["Beden"]["values"])


def test_an_option_the_results_do_not_use_is_not_a_facet(client, shop):
    shop.product("Elbise", [(shop.black, "M", 1)])

    data = get(client, q="elbise")

    assert list(option_facets(data)) == ["Renk", "Beden"]
    assert option_facets(get(client, q="yokböyleşey")) == {}


def test_counts_follow_the_other_options_but_not_their_own(client, shop):
    shop.product("P1", [(shop.black, "M", 1), (shop.red, "L", 1)])
    shop.product("P2", [(shop.black, "M", 1), (shop.black, "L", 1)])
    shop.product("P3", [(shop.red, "S", 1)])

    red = option_facets(get(client, option_value=[value_id("Renk", "Kırmızı")]))
    # Sizes shrink to what red comes in; the Renk facet keeps its alternatives.
    assert value_counts(red["Beden"]) == {"L": 1, "S": 1}
    assert value_counts(red["Renk"]) == {"Siyah": 2, "Kırmızı": 2}

    large = option_facets(get(client, option_value=[value_id("Beden", "L")]))
    assert value_counts(large["Renk"]) == {"Siyah": 1, "Kırmızı": 1}
    assert value_counts(large["Beden"]) == {"S": 1, "M": 2, "L": 2}


def test_facets_leave_out_sold_out_values_unless_stock_is_not_asked_for(client, shop):
    shop.product("P1", [(shop.black, "M", 1), (shop.red, "M", 0)])

    assert value_counts(option_facets(get(client))["Renk"]) == {"Siyah": 1}
    all_of_it = option_facets(get(client, in_stock="false"))
    assert value_counts(all_of_it["Renk"]) == {"Siyah": 1, "Kırmızı": 1}


def test_values_say_whether_they_are_chosen(client, shop):
    shop.product("P1", [(shop.black, "M", 1), (shop.red, "L", 1)])

    renk = option_facets(get(client, option_value=[value_id("Renk", "Siyah")]))["Renk"]

    assert {v["name"]: v["selected"] for v in renk["values"]} == {
        "Siyah": True,
        "Kırmızı": False,
    }


def test_an_old_size_link_still_filters_and_marks_its_value_chosen(client, shop):
    shop.product("Karışık", [(shop.black, "M", 2), (shop.red, "L", 2)])
    shop.product("Sadece M", [(shop.black, "M", 2)])

    data = get(client, size="L")

    assert titles(data) == ["Karışık"]
    beden = option_facets(data)["Beden"]
    # The size facet keeps its alternatives, as a chosen value of its own Option does.
    assert value_counts(beden) == {"M": 2, "L": 1}
    assert {v["name"]: v["selected"] for v in beden["values"]} == {
        "M": False,
        "L": True,
    }


def test_an_old_colour_link_still_filters_and_marks_its_value_chosen(client, shop):
    shop.product("Siyah", [(shop.black, "M", 2)])
    shop.product("Kırmızı", [(shop.red, "M", 2)])

    data = get(client, colour=shop.red.pk)

    assert titles(data) == ["Kırmızı"]
    renk = option_facets(data)["Renk"]
    assert value_counts(renk) == {"Siyah": 1, "Kırmızı": 1}
    assert {v["name"]: v["selected"] for v in renk["values"]} == {
        "Siyah": False,
        "Kırmızı": True,
    }


def test_unknown_value_ids_are_ignored(client, shop):
    shop.product("P1", [(shop.black, "M", 1)])

    assert titles(get(client, option_value=[999999])) == ["P1"]
