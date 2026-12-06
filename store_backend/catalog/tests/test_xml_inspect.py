"""Looking into an uploaded XML file: which elements repeat and what fields they hold,
with real sample values, so the Owner can map them. Nothing is imported or stored."""

from __future__ import annotations

from http import HTTPStatus

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from store_backend.catalog.tests import xml_samples
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

URL = "/api/admin/import-sources/inspect"
PRODUCT = "/catalog/products/product"
VARIANT = "/catalog/products/product/variants/variant"


@pytest.fixture
def owner_api(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def inspect(api, data: bytes, **form):
    return api.client.post(
        URL,
        {"file": SimpleUploadedFile("feed.xml", data, content_type="text/xml"), **form},
        headers=api.headers,
    )


def fields(body, key="fields"):
    return {f["path"]: f for f in body[key]}


def test_a_file_lists_the_elements_that_hold_items_with_their_counts(owner_api):
    body = inspect(owner_api, xml_samples.NESTED).json()
    counts = {e["path"]: e["count"] for e in body["elements"]}
    assert counts[PRODUCT] == 2  # noqa: PLR2004
    assert counts[VARIANT] == 3  # noqa: PLR2004
    # Plain text elements and the file's root are not things to pick.
    assert f"{PRODUCT}/title" not in counts
    assert "/catalog" not in counts
    assert body["fields"] == []
    assert body["item_count"] is None


def test_the_chosen_element_shows_every_field_with_real_sample_values(owner_api):
    body = inspect(owner_api, xml_samples.NESTED, item_path=PRODUCT).json()
    assert body["item_count"] == 2  # noqa: PLR2004
    shown = fields(body)
    assert shown["title"]["samples"] == ["Yazlık Elbise", "Keten Gömlek"]
    assert shown["@id"]["samples"] == ["P1", "P2"]
    assert shown["price"]["samples"] == ["199.90", "149.50"]
    assert shown["price/@currency"]["samples"] == ["TRY"]
    assert shown["category"]["samples"][0] == "Kadın > Elbise"
    assert shown["description"]["samples"] == ["<p>Hafif <b>kumaş</b></p>"]
    # A field only the first item has still shows.
    assert shown["brand"]["samples"] == ["Moda"]


def test_a_field_that_repeats_inside_one_item_says_so(owner_api):
    shown = fields(inspect(owner_api, xml_samples.NESTED, item_path=PRODUCT).json())
    assert shown["images/image"]["repeated"] is True
    assert shown["images/image"]["samples"] == [
        "https://sup.example/1.jpg",
        "https://sup.example/2.jpg",
    ]
    assert shown["title"]["repeated"] is False


def test_variant_fields_are_kept_apart_from_the_products(owner_api):
    body = inspect(
        owner_api,
        xml_samples.NESTED,
        item_path=PRODUCT,
        variant_path=VARIANT,
    ).json()
    assert body["variant_count"] == 3  # noqa: PLR2004
    variant = fields(body, "variant_fields")
    assert variant["@sku"]["samples"] == ["P1-K-M", "P1-K-L", "P2-M-M"]
    assert variant["colour"]["samples"] == ["Kırmızı", "Mavi"]
    assert variant["barcode"]["samples"] == ["4006381333931", "4006381333948"]
    product = fields(body)
    assert "colour" not in product
    assert not any(path.startswith("variants") for path in product)
    assert "title" in product


def test_at_most_three_distinct_samples_are_kept_and_long_ones_are_cut(owner_api):
    items = "".join(f"<i><v>{n % 5}</v><t>{'x' * 500}</t></i>" for n in range(20))
    data = f"<r>{items}</r>".encode()
    shown = fields(inspect(owner_api, data, item_path="/r/i").json())
    assert shown["v"]["samples"] == ["0", "1", "2"]
    assert len(shown["t"]["samples"][0]) == 200  # noqa: PLR2004


def test_flat_rows_are_read_the_same_way(owner_api):
    body = inspect(owner_api, xml_samples.FLAT, item_path="/rows/row").json()
    assert body["item_count"] == 3  # noqa: PLR2004
    assert fields(body)["model"]["samples"] == ["E-1", "G-2"]
    assert fields(body)["colour"]["samples"] == ["Siyah", "Mavi"]


def test_a_prefixed_google_style_feed_keeps_its_prefixes(owner_api):
    body = inspect(owner_api, xml_samples.RSS, item_path="/rss/channel/item").json()
    shown = fields(body)
    assert shown["g:id"]["samples"] == ["A1", "A2"]
    assert shown["g:price"]["samples"] == ["100.00 TRY", "80.00 TRY"]
    assert shown["title"]["samples"] == ["Elbise", "Gömlek"]


def test_an_element_that_is_not_in_the_file_is_refused(owner_api):
    response = inspect(owner_api, xml_samples.NESTED, item_path="/catalog/nope")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_a_variant_element_must_sit_inside_the_item(owner_api):
    response = inspect(
        owner_api,
        xml_samples.NESTED,
        item_path=PRODUCT,
        variant_path="/catalog/products",
    )
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


# --- unsafe and unreadable files --------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        xml_samples.BILLION_LAUGHS,
        xml_samples.EXTERNAL_ENTITY,
    ],
    ids=["entity expansion", "external entity"],
)
def test_entity_tricks_are_refused(owner_api, data):
    response = inspect(owner_api, data, item_path="/catalog/product")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "güvenli" in str(response.json())


def test_a_harmless_doctype_is_read_and_its_dtd_is_never_fetched(
    owner_api,
    monkeypatch,
):
    import socket  # noqa: PLC0415

    def no_network(*args, **kwargs):
        pytest.fail("the parser must not touch the network")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    response = inspect(
        owner_api,
        xml_samples.EXTERNAL_DTD,
        item_path="/catalog/product",
    )
    assert response.status_code == HTTPStatus.OK
    assert response.json()["item_count"] == 1


@pytest.mark.parametrize(
    "data",
    [b"", b"not xml at all", b"<a><b></a>", b"<a>\x00</a>"],
    ids=["empty", "text", "mismatched", "null byte"],
)
def test_an_unreadable_file_is_a_clear_422(owner_api, data):
    response = inspect(owner_api, data)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "XML" in str(response.json())


def test_a_file_over_the_size_limit_is_refused(owner_api, monkeypatch):
    from store_backend.services import xml_inspect  # noqa: PLC0415

    monkeypatch.setattr(xml_inspect, "MAX_BYTES", 100)
    response = inspect(owner_api, xml_samples.NESTED)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "büyük" in str(response.json())


def test_too_many_items_are_refused(owner_api, monkeypatch):
    from store_backend.services import xml_inspect  # noqa: PLC0415

    monkeypatch.setattr(xml_inspect, "MAX_ITEMS", 2)
    response = inspect(owner_api, xml_samples.FLAT, item_path="/rows/row")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "çok" in str(response.json())


def test_staff_may_not_inspect_a_file(api_for):
    staff = api_for(staff_member("Staff"), enrol=True)
    assert inspect(staff, xml_samples.NESTED).status_code == HTTPStatus.FORBIDDEN
