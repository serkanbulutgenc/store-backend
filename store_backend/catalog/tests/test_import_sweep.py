# ruff: noqa: F811
"""The hourly sweep: which sources are due for a scheduled fetch, and running them."""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from django.conf import settings

from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.catalog.tasks import fetch_due_sources
from store_backend.catalog.tests.test_import_scheduled import FEED
from store_backend.catalog.tests.test_import_scheduled import TOKEN
from store_backend.catalog.tests.test_import_scheduled import Feed
from store_backend.catalog.tests.test_xml_import import make_source
from store_backend.catalog.tests.test_xml_import import owner  # noqa: F401
from store_backend.catalog.tests.test_xml_import import store  # noqa: F401
from store_backend.services import import_scheduled

pytestmark = pytest.mark.django_db

# Istanbul is UTC+3 all year: 2026-12-07 10:00 UTC is 13:00 there.
NOON = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # 12:00 in Istanbul


@pytest.fixture
def feed(monkeypatch):
    return Feed(monkeypatch)


def source(store, schedule, last=None, name="Tedarikçi A", url=FEED):
    made = make_source(store, name=name, url=url, fetch_schedule=schedule)
    ImportSource.objects.filter(pk=made.pk).update(last_scheduled_at=last)
    made.refresh_from_db()
    return made


def due_names(now=NOON):
    return sorted(s.name for s in import_scheduled.due(now))


def test_a_source_that_is_off_is_never_due(store):
    source(store, "off")
    assert due_names() == []


def test_a_source_without_an_address_is_never_due(store):
    source(store, "hourly", url="")
    assert due_names() == []


@pytest.mark.parametrize(
    ("last", "is_due"),
    [
        (None, True),
        (NOON - timedelta(minutes=10), False),
        (NOON - timedelta(minutes=49), False),
        (NOON - timedelta(minutes=55), True),
        (NOON - timedelta(days=3), True),
    ],
)
def test_an_hourly_source_is_due_when_the_last_fetch_was_an_hour_ago(
    store,
    last,
    is_due,
):
    source(store, "hourly", last=last)
    assert due_names() == (["Tedarikçi A"] if is_due else [])


def test_a_daily_source_is_not_due_before_four_in_the_morning(store):
    source(store, "daily", last=NOON - timedelta(days=1))
    assert (
        due_names(datetime(2026, 12, 7, 0, 30, tzinfo=UTC)) == []
    )  # 03:30 in Istanbul


def test_a_daily_source_is_due_from_four_on_if_it_has_not_run_today(store):
    source(store, "daily", last=datetime(2026, 12, 6, 1, 5, tzinfo=UTC))
    assert due_names(datetime(2026, 12, 7, 1, 5, tzinfo=UTC)) == [
        "Tedarikçi A",
    ]  # 04:05
    assert due_names(NOON) == [
        "Tedarikçi A",
    ]  # still due later in the day (it was busy)


def test_a_daily_source_that_ran_today_waits_for_tomorrow(store):
    source(store, "daily", last=datetime(2026, 12, 7, 1, 5, tzinfo=UTC))  # 04:05 today
    assert due_names(NOON) == []
    assert due_names(datetime(2026, 12, 8, 1, 5, tzinfo=UTC)) == ["Tedarikçi A"]


def test_the_day_is_the_shops_day_not_utc(store):
    # 21:30 UTC on the 6th is 00:30 on the 7th in Istanbul: it already ran "today".
    source(store, "daily", last=datetime(2026, 12, 6, 21, 30, tzinfo=UTC))
    assert due_names(NOON) == []


def test_a_new_daily_source_is_due_at_the_first_sweep_after_four(store):
    source(store, "daily")
    assert due_names(datetime(2026, 12, 7, 0, 5, tzinfo=UTC)) == []  # 03:05
    assert due_names(datetime(2026, 12, 7, 1, 5, tzinfo=UTC)) == ["Tedarikçi A"]


def test_the_sweep_runs_the_due_sources_only(store, feed):
    source(store, "hourly", name="A")
    source(store, "off", name="B")
    source(store, "hourly", name="C", last=NOON - timedelta(minutes=5))
    result = import_scheduled.sweep(NOON)
    assert result == {"due": 1, "started": 1, "skipped": 0, "errors": 0}
    assert [r.source.name for r in ImportRun.objects.all()] == ["A"]


def test_a_source_with_a_run_going_is_skipped_and_counted(store, feed):
    busy = source(store, "hourly", name="A")
    ImportRun.objects.create(source=busy, status=ImportRun.Status.RUNNING)
    assert import_scheduled.sweep(NOON) == {
        "due": 1,
        "started": 0,
        "skipped": 1,
        "errors": 0,
    }


def test_one_source_crashing_does_not_stop_the_others(store, feed, monkeypatch, caplog):
    source(store, "hourly", name="A")
    source(store, "hourly", name="B")
    real = import_scheduled.run

    def crashing(src):
        if src.name == "A":
            msg = f"boom {FEED}"
            raise RuntimeError(msg)
        return real(src)

    monkeypatch.setattr(import_scheduled, "run", crashing)
    caplog.set_level(logging.DEBUG)
    result = import_scheduled.sweep(NOON)
    assert result == {"due": 2, "started": 1, "skipped": 0, "errors": 1}
    assert [r.source.name for r in ImportRun.objects.all()] == ["B"]
    assert TOKEN not in caplog.text
    assert "sup.example" not in caplog.text


def test_the_celery_task_runs_the_sweep(store, feed):
    source(store, "hourly")
    assert fetch_due_sources.apply().get()["started"] == 1


def test_the_sweep_is_on_the_beat_schedule_every_hour():
    entry = settings.CELERY_BEAT_SCHEDULE["fetch-due-import-sources"]
    assert entry["task"] == "store_backend.catalog.tasks.fetch_due_sources"
    assert entry["schedule"].minute == {5}
    assert entry["schedule"].hour == set(range(24))
