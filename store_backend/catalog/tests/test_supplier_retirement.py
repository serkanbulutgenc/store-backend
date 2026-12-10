"""The data of Suppliers and of fetch periods in hours is dropped (store-infra#282).

Postgres runs DDL inside a transaction, so migrating back and forth here is undone
with the rest of the test.
"""

from decimal import Decimal

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from store_backend.shop.tests.test_static_page_migration import latest
from store_backend.shop.tests.test_static_page_migration import migrate

pytestmark = pytest.mark.django_db

BEFORE = [("store_catalog", "0043_page_slug_redirects")]


def test_the_retired_columns_and_table_are_gone_from_the_database():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_name = 'store_catalog_supplier'"
            " OR column_name IN ('supplier_id', 'supplier_code', 'fetch_every_hours')",
        )
        assert cursor.fetchall() == []


def test_dropping_them_keeps_the_products_and_import_sources_that_had_them():
    old = migrate(BEFORE)
    product = old.get_model("catalogue", "Product").objects.create(title="Elbise")
    old.get_model("store_catalog", "ProductProfile").objects.create(
        product=product,
        slug="elbise",
        shelf_price=Decimal("500.00"),
        cost_price=Decimal("200.00"),
    )
    old.get_model("store_catalog", "ImportSource").objects.create(
        name="Toptancı",
        fetch_every_minutes=60,
    )
    with connection.cursor() as cursor:  # no model declares these any more
        cursor.execute(
            "INSERT INTO store_catalog_supplier (name, code) VALUES ('Moda', 'MD')"
            " RETURNING id",
        )
        cursor.execute(
            "UPDATE store_catalog_productprofile"
            " SET supplier_id = %s, supplier_code = 'MD-1'",
            [cursor.fetchone()[0]],
        )

    new = migrate(latest())

    profiles = new.get_model("store_catalog", "ProductProfile").objects
    assert list(profiles.values_list("slug", "cost_price")) == [
        ("elbise", Decimal("200.00")),
    ]
    sources = new.get_model("store_catalog", "ImportSource").objects
    assert list(sources.values_list("name", "fetch_every_minutes")) == [
        ("Toptancı", 60),
    ]


def test_the_previous_release_still_saves_products_and_import_sources():
    """v0.18.1 (catalogue migration 0043) declares none of them, so a rollback to it
    works without them."""
    previous = MigrationLoader(connection).project_state(BEFORE).apps
    product = previous.get_model("catalogue", "Product").objects.create(title="Etek")

    previous.get_model("store_catalog", "ProductProfile").objects.create(
        product=product,
        slug="etek",
        shelf_price=Decimal("300.00"),
    )
    previous.get_model("store_catalog", "ImportSource").objects.create(name="Depo")
