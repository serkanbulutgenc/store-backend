"""Suppliers are gone from the code; their data stays until the next release."""

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db


def test_the_previous_release_still_finds_the_supplier_table_and_columns():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_name = 'store_catalog_supplier'"
            " OR column_name IN ('supplier_id', 'supplier_code')",
        )
        found = set(cursor.fetchall())

    assert found >= {
        ("store_catalog_supplier", "name"),
        ("store_catalog_productprofile", "supplier_id"),
        ("store_catalog_productprofile", "supplier_code"),
    }
