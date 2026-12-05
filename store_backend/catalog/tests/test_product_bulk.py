"""Publish and draft in bulk (ADR 0015), and the audit trail of status changes."""

from http import HTTPStatus

import pytest
from django.contrib.auth.models import Permission
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import ProductStatus
from store_backend.catalog.tests.conftest import add_ready_photo
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

PRODUCTS = "/api/admin/products"
BULK = f"{PRODUCTS}/bulk/status"


def make(title, *, photo=True, status=ProductStatus.DRAFT):
    category = catalog.create_category(f"Giyim {title}")
    product = catalog.create_product(
        title=title,
        product_class=ProductClass.objects.get(name="Giyim"),
        category=category,
        shelf_price="100.00",
    )
    colour = catalog.create_colour(f"Renk {title}", "#000000")
    catalog.create_variant(product, colour=colour, size="M", stock=1)
    if photo:
        add_ready_photo(product)
    if status != ProductStatus.DRAFT:
        catalog.set_status(product, status)
    return product


def status_of(product):
    return catalog.get_product(product.pk).profile.status


def changes(product):
    entries = AuditEntry.objects.filter(
        action=audit.Action.PRODUCT_STATUS_CHANGE,
        target_id=str(product.pk),
    ).order_by("id")
    return [(e.before["status"], e.after["status"]) for e in entries]


@pytest.fixture
def staff(api_for):
    return api_for(staff_member("Staff"))


@pytest.fixture
def boss(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def results(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return {r["id"]: (r["outcome"], r["code"]) for r in response.json()}


def test_a_batch_publishes_what_it_can_and_says_why_not(staff):
    good = make("Elbise")
    bare = make("Fotoğrafsız", photo=False)
    live = make("Yayında", status=ProductStatus.PUBLISHED)

    response = staff.post(
        BULK,
        {"ids": [bare.pk, good.pk, live.pk, 999999], "status": "published"},
    )

    assert results(response) == {
        bare.pk: ("failed", "validation_error"),
        good.pk: ("ok", None),
        live.pk: ("skipped", None),
        999999: ("failed", "not_found"),
    }
    reasons = {r["id"]: r["message"] for r in response.json()}
    assert reasons[bare.pk] == "Yayınlamak için en az bir fotoğraf ekleyin."
    assert status_of(good) == "published"
    assert status_of(bare) == "draft"
    assert changes(good) == [("draft", "published")]
    assert changes(bare) == []
    assert changes(live) == []


@pytest.mark.parametrize("target", ["published", "draft"])
def test_a_batch_never_unarchives_even_for_the_owner(boss, target):
    archived = make("Eski", status=ProductStatus.ARCHIVED)

    response = boss.post(BULK, {"ids": [archived.pk], "status": target})

    assert results(response) == {archived.pk: ("failed", "archived")}
    assert status_of(archived) == "archived"


@pytest.mark.parametrize(
    "data",
    [
        {"ids": [1], "status": "archived"},
        {"ids": [], "status": "draft"},
        {"ids": list(range(101)), "status": "draft"},
        {"ids": [1, 1], "status": "draft"},
    ],
    ids=["archive", "none", "too-many", "twice"],
)
def test_a_batch_is_a_publish_or_draft_of_different_products(staff, data):
    response = staff.post(BULK, data)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content


def test_a_batch_needs_the_single_actions_permission(api_for):
    user = staff_member("Staff")
    permission = Permission.objects.get(codename="manage_products")
    for group in user.groups.all():
        group.permissions.remove(permission)
    product = make("Elbise")

    response = api_for(user).post(BULK, {"ids": [product.pk], "status": "published"})

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert status_of(product) == "draft"


def test_the_editors_changes_are_audited_and_a_repeat_is_not(boss):
    product = make("Elbise")
    url = f"{PRODUCTS}/{product.pk}/status"

    for status in ("published", "published", "archived", "draft"):
        assert boss.post(url, {"status": status}).status_code == HTTPStatus.OK

    assert changes(product) == [
        ("draft", "published"),
        ("published", "archived"),
        ("archived", "draft"),
    ]
