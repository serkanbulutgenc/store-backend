"""Gender and age group: a Product class default and a per-Product override."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from store_backend.catalog.tests.test_product_classes import URL
from store_backend.catalog.tests.test_product_classes import body
from store_backend.catalog.tests.test_product_classes import giyim
from store_backend.services import catalog
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner_api(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def listed_class(api, class_id):
    return next(c for c in api.get(URL).json() if c["id"] == class_id)


def defaults(data):
    return data["default_gender"], data["default_age_group"]


def test_a_class_starts_without_defaults(owner_api):
    assert defaults(listed_class(owner_api, giyim().pk)) == (None, None)


def test_the_owner_creates_a_class_with_defaults(owner_api):
    response = owner_api.post(
        URL,
        body(default_gender="female", default_age_group="adult"),
    )
    assert response.status_code == HTTPStatus.CREATED
    created = listed_class(owner_api, response.json()["id"])
    assert defaults(created) == ("female", "adult")


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


def test_the_owner_changes_and_clears_a_class_default(owner_api):
    url = f"{URL}/{giyim().pk}"
    owner_api.patch(url, {"default_gender": "female", "default_age_group": "adult"})
    owner_api.patch(url, {"default_gender": "unisex"})
    assert defaults(listed_class(owner_api, giyim().pk)) == ("unisex", "adult")
    owner_api.patch(url, {"default_gender": None})
    assert defaults(listed_class(owner_api, giyim().pk)) == (None, "adult")
    entry = AuditEntry.objects.filter(summary__contains="düzenlendi").latest("pk")
    assert entry.before["default_gender"] == "unisex"
    assert entry.after["default_gender"] is None


@pytest.mark.parametrize("field", ["default_gender", "default_age_group"])
def test_an_unknown_class_default_is_refused(owner_api, field):
    response = owner_api.patch(f"{URL}/{giyim().pk}", {field: "other"})
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert field in str(response.json())


def test_staff_may_not_change_a_class_default(staff_api):
    response = staff_api.patch(f"{URL}/{giyim().pk}", {"default_gender": "female"})
    assert response.status_code == HTTPStatus.FORBIDDEN


PRODUCTS = "/api/admin/products"


def set_class_defaults(api, **defaults):
    assert api.patch(f"{URL}/{giyim().pk}", defaults).status_code == HTTPStatus.OK


def effective(data):
    return (
        data["gender"],
        data["gender_inherited"],
        data["age_group"],
        data["age_group_inherited"],
    )


def product_body(**extra):
    category = catalog.create_category("Elbise Kat")
    return {
        "title": "Elbise",
        "product_class_id": giyim().pk,
        "category_id": category.pk,
        "shelf_price": "199.90",
        **extra,
    }


def read(api, product_id):
    return api.get(f"{PRODUCTS}/{product_id}").json()


def test_a_product_follows_its_class_until_overridden(owner_api, staff_api):
    product_id = staff_api.post(PRODUCTS, product_body()).json()["id"]
    assert effective(read(staff_api, product_id)) == (None, True, None, True)

    set_class_defaults(owner_api, default_gender="female", default_age_group="adult")
    assert effective(read(staff_api, product_id)) == ("female", True, "adult", True)

    url = f"{PRODUCTS}/{product_id}"
    response = staff_api.patch(url, {"gender": "unisex", "age_group": "kids"})
    assert response.status_code == HTTPStatus.OK
    assert effective(response.json()) == ("unisex", False, "kids", False)

    # A class change leaves an override alone.
    set_class_defaults(owner_api, default_gender="male", default_age_group="infant")
    assert effective(read(staff_api, product_id)) == ("unisex", False, "kids", False)

    cleared = staff_api.patch(url, {"gender": None}).json()
    assert effective(cleared) == ("male", True, "kids", False)


def test_a_product_can_be_created_with_an_override(staff_api):
    response = staff_api.post(
        PRODUCTS,
        product_body(gender="male", age_group="toddler"),
    )
    assert response.status_code == HTTPStatus.CREATED
    assert effective(response.json()) == ("male", False, "toddler", False)


@pytest.mark.parametrize("field", ["gender", "age_group"])
def test_an_unknown_product_value_is_refused(staff_api, field):
    product_id = staff_api.post(PRODUCTS, product_body()).json()["id"]
    response = staff_api.patch(f"{PRODUCTS}/{product_id}", {field: "other"})
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert field in str(response.json())
