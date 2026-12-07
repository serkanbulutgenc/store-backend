# ruff: noqa: F811, PLR2004
"""Two runs of one source never overlap, however they were started."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus

import pytest
from django.utils import timezone

from store_backend.catalog.models import ImportRun
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_import_fetch_api import fetch_run
from store_backend.catalog.tests.test_import_scheduled import FEED
from store_backend.catalog.tests.test_import_scheduled import Feed
from store_backend.catalog.tests.test_xml_import import RUNS
from store_backend.catalog.tests.test_xml_import import _commit_hooks  # noqa: F401
from store_backend.catalog.tests.test_xml_import import make_source
from store_backend.catalog.tests.test_xml_import import owner  # noqa: F401
from store_backend.catalog.tests.test_xml_import import owner_api  # noqa: F401
from store_backend.catalog.tests.test_xml_import import store  # noqa: F401
from store_backend.catalog.tests.test_xml_import import upload
from store_backend.services import import_scheduled
from store_backend.services import xml_import_apply

pytestmark = pytest.mark.django_db

Status = ImportRun.Status


@pytest.fixture
def feed(monkeypatch):
    return Feed(monkeypatch)


@pytest.fixture
def source(store, feed):
    return make_source(store, url=FEED, fetch_schedule="hourly")


def a_run(source, status, age=timedelta(minutes=5)):
    run = ImportRun.objects.create(source=source, status=status)
    ImportRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - age)
    return run


class Counted(Feed):
    def __init__(self, monkeypatch):
        super().__init__(monkeypatch)
        self.calls = 0

    def __call__(self, url, **options):
        self.calls += 1
        return super().__call__(url, **options)


@pytest.mark.parametrize("status", [Status.QUEUED, Status.RUNNING])
def test_a_scheduled_fetch_waits_while_a_run_is_going(source, status, monkeypatch):
    counted = Counted(monkeypatch)
    a_run(source, status)
    assert import_scheduled.run(source) is None
    assert counted.calls == 0  # not even fetched
    assert ImportRun.objects.count() == 1
    assert source.last_scheduled_at is None


@pytest.mark.parametrize("status", [Status.DONE, Status.STOPPED, Status.FAILED])
def test_a_finished_run_does_not_block(source, status):
    a_run(source, status)
    run = import_scheduled.run(source)
    assert run is not None
    assert ImportRun.objects.count() == 2


def test_a_run_of_another_source_does_not_block(source, store):
    other = make_source(store, name="Tedarikçi B", url=FEED)
    a_run(other, Status.RUNNING)
    assert import_scheduled.run(source) is not None


def test_a_run_stuck_for_two_hours_stops_blocking_and_is_marked_failed(source):
    stuck = a_run(source, Status.RUNNING, age=timedelta(hours=2, minutes=1))
    assert import_scheduled.run(source) is not None
    stuck.refresh_from_db()
    assert stuck.status == Status.FAILED
    assert stuck.finished_at is not None
    assert stuck.stopped_reasons


def test_a_run_going_for_an_hour_still_blocks(source):
    a_run(source, Status.RUNNING, age=timedelta(hours=1, minutes=59))
    assert import_scheduled.run(source) is None


def test_two_scheduled_fetches_in_a_row_make_one_run(source):
    first = import_scheduled.run(source)  # queued: its chunks have not run yet
    assert first is not None
    assert first.status == Status.QUEUED
    assert import_scheduled.run(source) is None
    assert ImportRun.objects.filter(source=source).count() == 1


def test_the_check_before_creating_a_run_holds_even_if_the_early_one_is_skipped(
    source,
    monkeypatch,
):
    a_run(source, Status.RUNNING)
    monkeypatch.setattr(xml_import_apply, "busy", lambda _source: False)
    assert import_scheduled.run(source) is None
    assert ImportRun.objects.count() == 1


def test_a_manual_upload_is_refused_while_a_run_is_going(owner_api, source):
    a_run(source, Status.RUNNING)
    response = upload(
        owner_api,
        RUNS.format(source.pk),
        xml_samples.NESTED,
        codes=["P1"],
    )
    assert response.status_code == HTTPStatus.CONFLICT
    assert ImportRun.objects.count() == 1


def test_a_manual_fetch_is_refused_while_a_run_is_going(owner_api, source):
    a_run(source, Status.QUEUED)
    response = fetch_run(owner_api, source, ["P1"])
    assert response.status_code == HTTPStatus.CONFLICT
    assert ImportRun.objects.count() == 1


def test_a_manual_run_can_start_once_the_other_has_finished(
    owner_api,
    source,
    django_capture_on_commit_callbacks,
):
    a_run(source, Status.DONE)
    with django_capture_on_commit_callbacks(execute=True):
        response = upload(
            owner_api,
            RUNS.format(source.pk),
            xml_samples.NESTED,
            codes=["P1"],
        )
    assert response.status_code == HTTPStatus.ACCEPTED
