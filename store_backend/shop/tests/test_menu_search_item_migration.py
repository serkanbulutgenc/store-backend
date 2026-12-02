"""The Legal page search is gone, so are the Menu items that opened it (ADR 0013).

Page items stay, even under a search item: they move up to where it was.
"""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db

BEFORE = [("shop", "0031_static_page_lifecycle_data")]


def migrate(targets):
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor.loader.build_graph()
    applied = [
        n
        for n in executor.loader.applied_migrations
        if n in executor.loader.graph.nodes
    ]
    return executor.loader.project_state(applied).apps


def test_search_items_go_and_page_items_under_them_stay():
    apps = migrate(BEFORE)
    menu_model, item = (
        apps.get_model("shop", "Menu"),
        apps.get_model("shop", "MenuItem"),
    )
    footer = menu_model.objects.get(key="footer")
    item.objects.filter(menu=footer).delete()
    group = item.objects.create(
        menu=footer,
        position=0,
        target_type="group",
        label="Grup",
    )
    search = item.objects.create(
        menu=footer,
        parent=group,
        position=0,
        target_type="builtin",
        builtin="legal_search",
    )
    privacy = item.objects.create(
        menu=footer,
        parent=search,
        position=0,
        target_type="static_page",
        static_page="privacy_notice",
    )
    lone = item.objects.create(
        menu=footer,
        position=1,
        target_type="builtin",
        builtin="legal_search",
    )
    keep = item.objects.create(
        menu=footer,
        position=2,
        target_type="builtin",
        builtin="home",
    )

    apps = migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    items = apps.get_model("shop", "MenuItem").objects

    assert not items.filter(builtin="legal_search").exists()
    assert items.get(pk=privacy.pk).parent_id == group.pk
    assert items.filter(pk__in=[group.pk, keep.pk]).count() == len([group, keep])
    assert not items.filter(pk=lone.pk).exists()
