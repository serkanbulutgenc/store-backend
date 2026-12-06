"""Import sources: a named XML origin and how its fields map to store fields."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from store_backend.catalog.models import ImportSource
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

URL = "/api/admin/import-sources"

NESTED_MAPPING = {
    "product_code": "@id",
    "title": "title",
    "category": "category",
    "price": "price",
    "variant_code": "@sku",
    "colour": "colour",
    "size": "size",
    "barcode": "barcode",
    "photos": "images/image",
}


def nested(**changes):
    body = {
        "name": "Tedarikçi A",
        "shape": "nested",
        "item_path": "/catalog/products/product",
        "variant_path": "/catalog/products/product/variants/variant",
        "mapping": dict(NESTED_MAPPING),
    }
    return {**body, **changes}


FLAT_MAPPING = {
    "title": "name",
    "category": "cat",
    "price": "price",
    "variant_code": "sku",
    "colour": "colour",
    "size": "size",
}


def flat(**changes):
    body = {
        "name": "Tedarikçi B",
        "shape": "flat",
        "item_path": "/rows/row",
        "group_field": "model",
        "mapping": dict(FLAT_MAPPING),
    }
    return {**body, **changes}


@pytest.fixture
def owner_api(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def create(api, body):
    return api.post(URL, body)


def refused(response, key=None):
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    if key:
        assert key in str(response.json())


# --- the list of store fields -------------------------------------------------


def test_the_store_fields_say_which_are_required_for_each_shape(owner_api):
    rows = {f["key"]: f for f in owner_api.get(f"{URL}/fields").json()}
    assert rows["title"]["level"] == "product"
    assert rows["colour"]["level"] == "variant"
    assert rows["photos"]["multiple"] is True
    assert rows["title"]["required_for"] == ["nested", "flat"]
    assert rows["product_code"]["required_for"] == ["nested"]
    assert rows["barcode"]["required_for"] == []
    for key in ("gender", "age_group", "brand", "description", "stock"):
        assert key in rows


# --- create, read, reuse --------------------------------------------------------


def test_the_owner_saves_a_nested_source_and_gets_the_same_mapping_back(owner_api):
    response = create(owner_api, nested())
    assert response.status_code == HTTPStatus.CREATED
    saved = response.json()
    again = owner_api.get(f"{URL}/{saved['id']}").json()
    assert again["mapping"] == NESTED_MAPPING
    assert again["variant_path"] == "/catalog/products/product/variants/variant"
    assert [s["name"] for s in owner_api.get(URL).json()] == ["Tedarikçi A"]


def test_the_owner_saves_a_flat_source_grouped_by_a_field(owner_api):
    response = create(owner_api, flat())
    assert response.status_code == HTTPStatus.CREATED
    assert response.json()["group_field"] == "model"
    assert response.json()["variant_path"] == ""


# --- what a saved mapping must have --------------------------------------------


@pytest.mark.parametrize("key", ["product_code", "title", "category", "price"])
@pytest.mark.parametrize("missing", ["absent", "blank"])
def test_a_nested_mapping_needs_every_required_product_field(owner_api, key, missing):
    mapping = {k: v for k, v in NESTED_MAPPING.items() if k != key}
    if missing == "blank":
        mapping[key] = "  "
    refused(create(owner_api, nested(mapping=mapping)), key)
    assert ImportSource.objects.count() == 0


@pytest.mark.parametrize("key", ["variant_code", "colour", "size"])
def test_a_nested_mapping_needs_every_required_variant_field(owner_api, key):
    mapping = {k: v for k, v in NESTED_MAPPING.items() if k != key}
    refused(create(owner_api, nested(mapping=mapping)), key)


@pytest.mark.parametrize("key", ["title", "category", "price", "variant_code"])
def test_a_flat_mapping_needs_its_required_fields(owner_api, key):
    mapping = {k: v for k, v in FLAT_MAPPING.items() if k != key}
    refused(create(owner_api, flat(mapping=mapping)), key)


def test_a_flat_source_needs_the_field_that_groups_its_rows(owner_api):
    refused(create(owner_api, flat(group_field="")), "group_field")


def test_a_flat_source_has_no_variant_element(owner_api):
    refused(create(owner_api, flat(variant_path="/rows/row/v")), "variant_path")


def test_a_nested_source_needs_a_variant_element_inside_the_product(owner_api):
    refused(create(owner_api, nested(variant_path="")), "variant_path")
    refused(create(owner_api, nested(variant_path="/catalog/other")), "variant_path")


def test_a_product_code_is_not_needed_when_rows_are_grouped_by_a_field(owner_api):
    assert create(owner_api, flat()).status_code == HTTPStatus.CREATED


def test_an_unknown_store_field_is_refused(owner_api):
    refused(
        create(owner_api, nested(mapping={**NESTED_MAPPING, "colour2": "x"})),
        "colour2",
    )


@pytest.mark.parametrize(
    "path",
    [
        "../title",
        "/title",
        "a//b",
        "a b",
        "title/",
        "@",
        "a/@b/c",
        "a[1]",
        "a|b",
        "x" * 300,
    ],
)
def test_a_path_that_is_not_a_plain_field_path_is_refused(owner_api, path):
    refused(
        create(owner_api, nested(mapping={**NESTED_MAPPING, "title": path})),
        "title",
    )


@pytest.mark.parametrize(
    "path",
    ["title", "@id", "price/@currency", "g:price", "a/b/c"],
)
def test_attribute_prefixed_and_nested_paths_are_accepted(owner_api, path):
    body = nested(name=f"S {path}", mapping={**NESTED_MAPPING, "title": path})
    assert create(owner_api, body).status_code == HTTPStatus.CREATED


def test_an_element_path_must_be_absolute_and_plain(owner_api):
    for bad in ("", "catalog/product", "/a//b", "/a[1]", "/a/@b"):
        refused(create(owner_api, nested(item_path=bad, variant_path=f"{bad}/v")))


def test_a_name_is_needed_and_not_reused(owner_api):
    refused(create(owner_api, nested(name="  ")), "name")
    create(owner_api, nested())
    assert create(owner_api, nested()).status_code == HTTPStatus.CONFLICT


def test_an_unknown_shape_is_refused(owner_api):
    assert create(owner_api, nested(shape="other")).status_code == (
        HTTPStatus.UNPROCESSABLE_ENTITY
    )


# --- change and delete -----------------------------------------------------------


def test_the_owner_renames_and_remaps_a_source(owner_api):
    saved = create(owner_api, nested()).json()
    url = f"{URL}/{saved['id']}"
    response = owner_api.patch(
        url,
        {"name": "Yeni ad", "mapping": {**NESTED_MAPPING, "title": "name"}},
    )
    assert response.status_code == HTTPStatus.OK
    again = owner_api.get(url).json()
    assert again["name"] == "Yeni ad"
    assert again["mapping"]["title"] == "name"
    assert again["item_path"] == "/catalog/products/product"


def test_a_change_is_checked_as_a_whole_and_a_bad_one_changes_nothing(owner_api):
    saved = create(owner_api, nested()).json()
    url = f"{URL}/{saved['id']}"
    refused(owner_api.patch(url, {"shape": "flat"}), "variant_path")
    refused(owner_api.patch(url, {"shape": "flat", "variant_path": ""}), "group_field")
    refused(owner_api.patch(url, {"mapping": {"title": "t"}}))
    assert owner_api.get(url).json()["shape"] == "nested"
    assert owner_api.get(url).json()["mapping"] == NESTED_MAPPING


def test_the_owner_deletes_a_source(owner_api):
    saved = create(owner_api, nested()).json()
    assert owner_api.delete(f"{URL}/{saved['id']}").status_code == HTTPStatus.NO_CONTENT
    assert ImportSource.objects.count() == 0
    assert owner_api.get(f"{URL}/{saved['id']}").status_code == HTTPStatus.NOT_FOUND


# --- who may ----------------------------------------------------------------------


def test_staff_may_not_touch_import_sources(api_for, owner_api):
    saved = create(owner_api, nested()).json()
    staff = api_for(staff_member("Staff"), enrol=True)
    for call in (
        staff.get(URL),
        staff.get(f"{URL}/{saved['id']}"),
        staff.get(f"{URL}/fields"),
        staff.post(URL, nested(name="Başka")),
        staff.patch(f"{URL}/{saved['id']}", {"name": "x"}),
        staff.delete(f"{URL}/{saved['id']}"),
    ):
        assert call.status_code == HTTPStatus.FORBIDDEN
    assert ImportSource.objects.count() == 1
