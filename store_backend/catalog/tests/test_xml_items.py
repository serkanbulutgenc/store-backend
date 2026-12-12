"""Reading a file's items through a source's mapping (no database needed)."""

from __future__ import annotations

import pytest

from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ImportSource
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_import_sources import FLAT_MAPPING
from store_backend.catalog.tests.test_import_sources import NESTED_MAPPING
from store_backend.services import xml_items

COLOUR, SIZE = "option:1", "option:2"  # the mapping keys of two Options
OPTIONS = {COLOUR: "colour", SIZE: "size"}


def nested_source(**changes) -> ImportSource:
    values = {
        "shape": "nested",
        "item_path": "/catalog/products/product",
        "variant_path": "/catalog/products/product/variants/variant",
        "mapping": {
            **NESTED_MAPPING,
            **OPTIONS,
            "brand": "brand",
            "stock": "stock",
        },
    }
    return ImportSource(**{**values, **changes})


def flat_source(**changes) -> ImportSource:
    values = {
        "shape": "flat",
        "item_path": "/rows/row",
        "group_field": "model",
        "mapping": {**FLAT_MAPPING, **OPTIONS},
    }
    return ImportSource(**{**values, **changes})


def test_a_nested_file_gives_each_product_its_fields_and_variants():
    items = xml_items.read(xml_samples.NESTED, nested_source())
    assert [i.code for i in items] == ["P1", "P2"]
    first = items[0]
    assert first.product["title"] == ["Yazlık Elbise"]
    assert first.product["brand"] == ["Moda"]
    assert first.product["photos"] == [
        "https://sup.example/1.jpg",
        "https://sup.example/2.jpg",
    ]
    assert first.product["price"] == ["199.90"]
    assert [v["variant_code"] for v in first.variants] == [["P1-K-M"], ["P1-K-L"]]
    assert first.variants[0][COLOUR] == ["Kırmızı"]
    assert first.variants[0]["barcode"] == ["4006381333931"]
    assert first.variants[1]["stock"] == ["0"]
    assert [v[SIZE] for v in items[1].variants] == [["M"]]


def test_a_products_fields_do_not_pick_up_its_variants_values():
    # `size` is a variant field; the product must not collect it from its variants.
    items = xml_items.read(xml_samples.NESTED, nested_source())
    assert SIZE not in items[0].product
    assert COLOUR not in items[0].product


def test_a_flat_file_groups_its_rows_into_products_in_file_order():
    items = xml_items.read(xml_samples.FLAT, flat_source())
    assert [i.code for i in items] == ["E-1", "G-2"]
    assert items[0].product["title"] == ["Elbise"]
    assert [v["variant_code"] for v in items[0].variants] == [["E-1-S"], ["E-1-M"]]
    assert items[0].variants[1][SIZE] == ["M"]
    assert items[1].variants[0][COLOUR] == ["Mavi"]


def test_an_item_without_a_code_has_none():
    raw = b"<c><products><product><title>X</title></product></products></c>"
    source = nested_source(
        item_path="/c/products/product",
        variant_path="/c/products/product/variant",
    )
    items = xml_items.read(raw, source)
    assert items[0].code is None
    assert items[0].variants == []


@pytest.mark.parametrize(
    "raw",
    [
        b"<a><b>",
        b'<!DOCTYPE x [<!ENTITY e "boom">]><x>&e;</x>',
    ],
)
def test_an_unreadable_or_unsafe_file_is_refused_whole(raw):
    with pytest.raises(UnprocessableError):
        xml_items.read(raw, nested_source())
