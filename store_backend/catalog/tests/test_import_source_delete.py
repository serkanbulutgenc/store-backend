# ruff: noqa: F811
"""Deleting an Import source: Owner-only, audited, never under a run (ADR 0005)."""

from datetime import timedelta
from http import HTTPStatus

import pytest
from django.utils import timezone
from oscar.apps.catalogue.models import Product

from store_backend.catalog.models import ImportedItem
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.catalog.tests.test_admin_api import staff_api  # noqa: F401
from store_backend.catalog.tests.test_xml_import import make_source
from store_backend.catalog.tests.test_xml_import import owner  # noqa: F401
from store_backend.catalog.tests.test_xml_import import owner_api  # noqa: F401
from store_backend.catalog.tests.test_xml_import import store  # noqa: F401
from store_backend.staff.models import AuditEntry

pytestmark = pytest.mark.django_db

Status = ImportRun.Status
URL = "/api/admin/import-sources"


def linked(source, store):
    product = Product.objects.create(
        title="Elbise",
        structure=Product.PARENT,
        product_class=store["class"],
    )
    ImportedItem.objects.create(source=source, code="P1", product=product)
    return product


def test_deleting_keeps_the_products_and_drops_the_history(owner_api, store):
    source = make_source(store)
    product = linked(source, store)
    ImportRun.objects.create(source=source, status=Status.DONE)
    assert owner_api.get(f"{URL}/{source.pk}").json()["linked_products"] == 1

    response = owner_api.delete(f"{URL}/{source.pk}")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert not ImportSource.objects.exists()
    assert not ImportRun.objects.exists()
    assert not ImportedItem.objects.exists()
    assert Product.objects.filter(pk=product.pk).exists()


def test_the_delete_is_written_to_the_audit_log(owner_api, store):
    source = make_source(store, url="https://sup.example/f.xml?token=s3cr3t")
    linked(source, store)

    owner_api.delete(f"{URL}/{source.pk}")

    entry = AuditEntry.objects.get(action="import_source_deleted")
    assert source.name in entry.summary
    assert entry.before == {"name": source.name, "linked_products": 1}
    assert "s3cr3t" not in f"{entry.summary}{entry.before}{entry.after}"


@pytest.mark.parametrize("status", [Status.QUEUED, Status.RUNNING])
def test_a_source_with_an_import_going_is_not_deleted(owner_api, store, status):
    source = make_source(store)
    ImportRun.objects.create(source=source, status=status)

    response = owner_api.delete(f"{URL}/{source.pk}")

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "import_running"
    assert ImportSource.objects.filter(pk=source.pk).exists()
    assert not AuditEntry.objects.filter(action="import_source_deleted").exists()


def test_a_run_stuck_for_hours_does_not_block_the_delete(owner_api, store):
    source = make_source(store)
    run = ImportRun.objects.create(source=source, status=Status.RUNNING)
    ImportRun.objects.filter(pk=run.pk).update(
        created_at=timezone.now() - timedelta(hours=3),
    )

    assert owner_api.delete(f"{URL}/{source.pk}").status_code == HTTPStatus.NO_CONTENT


def test_staff_cannot_delete_a_source(staff_api, store):
    source = make_source(store)
    assert staff_api.delete(f"{URL}/{source.pk}").status_code == HTTPStatus.FORBIDDEN
    assert ImportSource.objects.filter(pk=source.pk).exists()
