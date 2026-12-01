# ruff: noqa: PLR2004
"""The rename from Legal page to Static page keeps all data (ADR 0013).

Postgres runs DDL inside a transaction, so migrating back and forth here is undone
with the rest of the test.
"""

from decimal import Decimal

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

pytestmark = pytest.mark.django_db

BEFORE = [
    ("shop", "0027_drop_retired_settings_columns"),
    ("staff", "0022_edit_homepage_permission"),
]
PAGE = "returns_withdrawal"
REQUIRED = {
    "distance_sales_contract",
    "pre_information_form",
    "returns_withdrawal",
    "privacy_notice",
    "delivery_shipping",
    "payment_methods",
    "about_contact",
}


def migrate(targets):
    """Migrate to `targets` and return the models as they are there."""
    with connection.cursor() as cursor:
        # ALTER TABLE refuses to run while deferred foreign key checks are waiting.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor.loader.build_graph()
    applied = list(executor.loader.applied_migrations)
    state = executor.loader.project_state(
        [node for node in applied if node in executor.loader.graph.nodes],
    )
    return state.apps


def latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


def old_data(apps):
    user = apps.get_model("users", "User").objects.create(email="eski@example.com")
    versions = apps.get_model("shop", "LegalPageVersion")
    versions.objects.create(
        page=PAGE,
        version=2,
        title="İkinci metin",
        body="Yeni",
        created_by=user,
    )
    slugs = apps.get_model("shop", "LegalPageSlug")
    slugs.objects.filter(page=PAGE).update(is_current=False)
    slugs.objects.create(page=PAGE, slug="iade", is_current=True)
    order = apps.get_model("order", "Order").objects.create(
        number="AT-ESKI1",
        currency="TRY",
        total_incl_tax=Decimal("100.00"),
        total_excl_tax=Decimal("83.33"),
        date_placed=timezone.now(),
    )
    apps.get_model("shop", "ConsentRecord").objects.create(
        order=order,
        contract_acknowledged=True,
        legal_versions={PAGE: "2"},
    )
    menu = apps.get_model("shop", "Menu").objects.get(key="footer")
    apps.get_model("shop", "MenuItem").objects.create(
        menu=menu,
        position=99,
        target_type="legal_page",
        legal_page=PAGE,
        label="İadeler",
    )
    permission = apps.get_model("auth", "Permission").objects.get(
        content_type__app_label="staff",
        codename="manage_legal_pages",
    )
    # A role someone gave the permission to by hand keeps it too.
    role = apps.get_model("auth", "Group").objects.create(name="Editor")
    role.permissions.add(permission)


def test_the_rename_keeps_versions_addresses_consents_menus_and_permissions():
    before = migrate(BEFORE)
    old_data(before)
    versions_before = list(
        before.get_model("shop", "LegalPageVersion")
        .objects.order_by("page", "version")
        .values("page", "version", "title", "body", "created_by", "created_at"),
    )
    slugs_before = list(
        before.get_model("shop", "LegalPageSlug")
        .objects.order_by("id")
        .values("page", "slug", "is_current"),
    )
    items_before = before.get_model("shop", "MenuItem").objects.count()

    after = migrate(latest())

    versions = after.get_model("shop", "StaticPageVersion").objects
    assert (
        list(
            versions.order_by("page", "version").values(
                "page",
                "version",
                "title",
                "body",
                "created_by",
                "created_at",
            ),
        )
        == versions_before
    )
    slugs = after.get_model("shop", "StaticPageSlug").objects
    assert (
        list(slugs.order_by("id").values("page", "slug", "is_current")) == slugs_before
    )
    pages = after.get_model("shop", "StaticPage").objects
    assert set(pages.filter(is_required=True).values_list("key", flat=True)) == REQUIRED
    assert pages.count() == len(REQUIRED)
    consent = after.get_model("shop", "ConsentRecord").objects.get()
    assert consent.required_page_versions == {PAGE: "2"}
    items = after.get_model("shop", "MenuItem").objects
    assert items.count() == items_before
    assert not items.filter(target_type="legal_page").exists()
    item = items.get(label="İadeler")
    assert (item.target_type, item.static_page) == ("static_page", PAGE)
    permissions = after.get_model("auth", "Permission").objects.filter(
        content_type__app_label="staff",
    )
    assert not permissions.filter(codename="manage_legal_pages").exists()
    renamed = permissions.get(codename="manage_static_pages")
    assert set(renamed.group_set.values_list("name", flat=True)) == {"Owner", "Editor"}


def test_existing_pages_become_published_and_leave_reserved_addresses():
    before = migrate([("shop", "0029_static_page_data")])
    versions = before.get_model("shop", "StaticPageVersion").objects
    versions.create(page=PAGE, version=2, title="İkinci metin", body="Yeni\n")
    slugs = before.get_model("shop", "StaticPageSlug").objects
    slugs.filter(page=PAGE).update(is_current=False)
    slugs.create(page=PAGE, slug="hesap", is_current=True)
    slugs.create(page="privacy_notice", slug="hesap-2", is_current=False)

    after = migrate(latest())

    page = after.get_model("shop", "StaticPage").objects.get(key=PAGE)
    assert (page.title, page.body, page.status) == (
        "İkinci metin",
        "Yeni",
        "published",
    )
    assert page.published_at
    statuses = after.get_model("shop", "StaticPage").objects.values_list("status")
    assert {s for (s,) in statuses} == {"published"}
    rows = after.get_model("shop", "StaticPageSlug").objects
    assert rows.get(page=PAGE, is_current=True).slug == "hesap-3"
    assert set(rows.filter(page=PAGE).values_list("slug", flat=True)) == {
        "iade-ve-cayma-kosullari",
        "hesap",
        "hesap-3",
    }
    assert not rows.filter(was_published=False).exists()


def test_the_rename_can_be_undone():
    before = migrate(BEFORE)

    items = before.get_model("shop", "MenuItem").objects
    assert items.filter(target_type="legal_page").count() == 7
    assert (
        before.get_model("auth", "Permission")
        .objects.filter(codename="manage_legal_pages")
        .exists()
    )
    migrate(latest())
