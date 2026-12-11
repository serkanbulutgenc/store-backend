"""Order lines placed before this release get their options from today's data."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from oscar.apps.order.models import Line

from store_backend.shop.models import OrderLineOption
from store_backend.shop.tests.test_order_line_options import saved
from store_backend.shop.tests.test_order_line_options import sold_as
from store_backend.shop.tests.test_returns import place

pytestmark = pytest.mark.django_db

BEFORE = [("shop", "0033_order_line_option")]


def migrate(targets):
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    MigrationExecutor(connection).migrate(targets)


def test_existing_lines_are_filled_in(shop):
    shoe = place(sold_as("Ayakkabı", "38"))
    scarf = place(sold_as("Aksesuar", "Tek Ebat"))
    gone = place(sold_as("Sütyen", "75B"))
    Line.objects.filter(order__number=gone["number"]).update(product=None)
    migrate(BEFORE)
    OrderLineOption.objects.all().delete()

    migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    assert saved(shoe) == [("Renk", "Siyah", "colour"), ("Numara", "38", "size")]
    assert saved(scarf) == [("Renk", "Siyah", "colour"), ("Beden", "Tek Ebat", "size")]
    assert saved(gone) == []
