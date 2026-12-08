"""Saved fetch periods move from hours to minutes without losing the Owner's choice.

Postgres runs DDL inside a transaction, so migrating back and forth here is undone
with the rest of the test.
"""

import pytest
from django.db import connection

from store_backend.shop.tests.test_static_page_migration import latest
from store_backend.shop.tests.test_static_page_migration import migrate

pytestmark = pytest.mark.django_db

BEFORE = [("store_catalog", "0040_retire_suppliers")]


def test_hours_round_up_to_the_next_step_and_stop_at_two_days():
    old = migrate(BEFORE).get_model("store_catalog", "ImportSource")
    for hours in (None, 1, 5, 24, 25, 168):
        old.objects.create(name=str(hours), fetch_every_hours=hours)

    new = migrate(latest()).get_model("store_catalog", "ImportSource")

    assert dict(new.objects.values_list("name", "fetch_every_minutes")) == {
        "None": None,
        "1": 60,
        "5": 360,
        "24": 1440,
        "25": 2160,
        "168": 2880,
    }
    with connection.cursor() as cursor:  # the previous release still reads hours
        cursor.execute(
            "SELECT fetch_every_hours FROM store_catalog_importsource"
            " WHERE name = '168'",
        )
        assert cursor.fetchone() == (168,)
