"""Colours, Brands, Suppliers and Product classes in bulk (ADR 0015)."""

from http import HTTPStatus

import pytest
from django.contrib.auth.models import Permission
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import Brand
from store_backend.catalog.models import Colour
from store_backend.catalog.models import Supplier
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.services import product_classes
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

ADMIN = "/api/admin"
COLOUR_ACTIVE = f"{ADMIN}/colours/bulk/active"


@pytest.fixture
def staff(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def boss(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def results(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return {r["id"]: (r["outcome"], r["code"]) for r in response.json()}


def switches(colour):
    return list(
        AuditEntry.objects.filter(
            action__in=["colour_activated", "colour_deactivated"],
            target_id=str(colour.pk),
        )
        .order_by("id")
        .values_list("action", flat=True),
    )


def active(colour):
    colour.refresh_from_db()
    return colour.is_active


def test_a_batch_deactivates_colours_and_skips_those_already_off(boss):
    on = catalog.create_colour("Siyah", "#000000")
    off = catalog.create_colour("Beyaz", "#ffffff")
    Colour.objects.filter(pk=off.pk).update(is_active=False)

    response = boss.post(
        COLOUR_ACTIVE,
        {"ids": [on.pk, off.pk, 999999], "is_active": False},
    )

    assert results(response) == {
        on.pk: ("ok", None),
        off.pk: ("skipped", None),
        999999: ("failed", "not_found"),
    }
    assert not active(on)
    assert switches(on) == [audit.Action.COLOUR_DEACTIVATED]
    assert switches(off) == []


def test_the_single_toggle_audits_a_change_and_not_a_repeat(boss):
    colour = catalog.create_colour("Siyah", "#000000")
    url = f"{ADMIN}/colours/{colour.pk}"

    for is_active in (False, False, True):
        response = boss.patch(url, {"is_active": is_active})
        assert response.status_code == HTTPStatus.OK
        assert response.json()["is_active"] is is_active

    assert switches(colour) == ["colour_deactivated", "colour_activated"]


BRAND_DELETE = f"{ADMIN}/brands/bulk/delete"


def deletions(action):
    entries = AuditEntry.objects.filter(action=action).order_by("id")
    return [e.target_id for e in entries]


def product(**kwargs):
    return catalog.create_product(
        title="Elbise",
        product_class=ProductClass.objects.get(name="Giyim"),
        category=catalog.create_category("Giyim"),
        shelf_price="100.00",
        **kwargs,
    )


def reasons(response):
    return {r["id"]: r["message"] for r in response.json()}


def test_a_batch_deletes_the_unused_brands_and_says_why_not_the_rest(boss):
    used = catalog.create_brand("Aura")
    unused = catalog.create_brand("Eski")
    product(brand=used)

    response = boss.post(BRAND_DELETE, {"ids": [used.pk, unused.pk, 999999]})

    assert results(response) == {
        used.pk: ("failed", "brand_in_use"),
        unused.pk: ("ok", None),
        999999: ("failed", "not_found"),
    }
    assert reasons(response)[used.pk] == "Bu markayı 1 ürün kullanıyor; silinemez."
    assert list(Brand.objects.values_list("pk", flat=True)) == [used.pk]
    assert deletions(audit.Action.BRAND_DELETED) == [str(unused.pk)]


def test_a_batch_deletes_the_unused_suppliers_and_says_why_not_the_rest(boss):
    used = catalog.create_supplier("Mersin Toptan", "MT")
    unused = catalog.create_supplier("Eski", "ES")
    product(supplier=used)

    response = boss.post(
        f"{ADMIN}/suppliers/bulk/delete",
        {"ids": [used.pk, unused.pk, 999999]},
    )

    assert results(response) == {
        used.pk: ("failed", "supplier_in_use"),
        unused.pk: ("ok", None),
        999999: ("failed", "not_found"),
    }
    assert reasons(response)[used.pk] == (
        "Bu tedarikçiyi 1 ürün kullanıyor; silinemez."
    )
    assert list(Supplier.objects.values_list("pk", flat=True)) == [used.pk]
    assert deletions(audit.Action.SUPPLIER_DELETED) == [str(unused.pk)]


def test_a_batch_deletes_the_unused_colours_and_says_why_not_the_rest(boss):
    used = catalog.create_colour("Siyah", "#000000")
    unused = catalog.create_colour("Beyaz", "#ffffff")
    catalog.create_variant(product(), colour=used, size="M", stock=1)

    response = boss.post(
        f"{ADMIN}/colours/bulk/delete",
        {"ids": [used.pk, unused.pk, 999999]},
    )

    assert results(response) == {
        used.pk: ("failed", "colour_in_use"),
        unused.pk: ("ok", None),
        999999: ("failed", "not_found"),
    }
    assert reasons(response)[used.pk] == (
        "Bu rengi 1 varyant kullanıyor; silinemez. Pasif yapabilirsiniz."
    )
    assert list(Colour.objects.values_list("pk", flat=True)) == [used.pk]
    assert deletions(audit.Action.COLOUR_DELETED) == [str(unused.pk)]


def test_a_batch_deletes_the_unused_classes_and_says_why_not_the_rest(boss):
    used = ProductClass.objects.get(name="Giyim")
    product()
    unused = product_classes.create(
        None,
        name="Eski",
        size_scheme="letters",
        default_kdv_rate="20",
    )
    profile_id = str(unused.profile.pk)

    response = boss.post(
        f"{ADMIN}/product-classes/bulk/delete",
        {"ids": [used.pk, unused.pk, 999999]},
    )

    assert results(response) == {
        used.pk: ("failed", "product_class_in_use"),
        unused.pk: ("ok", None),
        999999: ("failed", "not_found"),
    }
    assert reasons(response)[used.pk] == (
        "Bu sınıfta 1 ürün var; önce ürünleri başka sınıfa taşıyın."
    )
    assert not ProductClass.objects.filter(pk=unused.pk).exists()
    assert ProductClass.objects.filter(pk=used.pk).exists()
    deleted = AuditEntry.objects.filter(summary__startswith="Ürün sınıfı silindi")
    assert [e.target_id for e in deleted] == [profile_id]


@pytest.mark.parametrize("kind", ["colours", "brands", "suppliers"])
def test_a_batch_delete_is_the_owners_like_the_single_one(staff, kind):
    colour = catalog.create_colour("Siyah", "#000000")
    brand = catalog.create_brand("Aura")
    supplier = catalog.create_supplier("Mersin Toptan", "MT")
    row = {"colours": colour, "brands": brand, "suppliers": supplier}[kind]

    response = staff.post(f"{ADMIN}/{kind}/bulk/delete", {"ids": [row.pk]})

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert type(row).objects.filter(pk=row.pk).exists()


@pytest.mark.parametrize(
    ("url", "data", "codename"),
    [
        (COLOUR_ACTIVE, {"is_active": False}, "manage_colours"),
        (f"{ADMIN}/product-classes/bulk/delete", {}, "manage_product_classes"),
    ],
    ids=["colour-status", "class-delete"],
)
def test_a_batch_needs_the_single_actions_permission(api_for, url, data, codename):
    user = staff_member("Staff")
    permission = Permission.objects.get(codename=codename)
    user.user_permissions.remove(permission)
    for group in user.groups.all():
        group.permissions.remove(permission)

    response = api_for(user).post(url, {"ids": [1], **data})

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content


@pytest.mark.parametrize(
    "url",
    [
        COLOUR_ACTIVE,
        f"{ADMIN}/colours/bulk/delete",
        f"{ADMIN}/brands/bulk/delete",
        f"{ADMIN}/suppliers/bulk/delete",
        f"{ADMIN}/product-classes/bulk/delete",
    ],
)
@pytest.mark.parametrize(
    "ids",
    [[], list(range(1, 102)), [1, 1]],
    ids=["none", "too-many", "twice"],
)
def test_a_batch_is_of_up_to_100_different_rows(boss, url, ids):
    response = boss.post(url, {"ids": ids, "is_active": True})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
