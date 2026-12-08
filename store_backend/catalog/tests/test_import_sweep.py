# ruff: noqa: F811
"""The sweep, every five minutes: which sources are due, and fetching them."""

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


def source(store, minutes, last=None, name="Tedarikçi A", url=FEED):
    made = make_source(store, name=name, url=url, fetch_every_minutes=minutes)
    ImportSource.objects.filter(pk=made.pk).update(last_scheduled_at=last)
    made.refresh_from_db()
    return made


def due_names(now=NOON):
    return sorted(s.name for s in import_scheduled.due(now))


def test_a_source_that_is_off_is_never_due(store):
    source(store, None)
    assert due_names() == []


def test_a_source_without_an_address_is_never_due(store):
    source(store, 60, url="")
    assert due_names() == []


@pytest.mark.parametrize(
    ("minutes", "since", "is_due"),
    [
        (5, None, True),
        (5, timedelta(minutes=2), False),
        (5, timedelta(minutes=5), True),
        # a little slack, so a sweep a few seconds early does not wait another round
        (5, timedelta(minutes=4), True),
        (10, timedelta(minutes=5), False),
        (10, timedelta(minutes=10), True),
        (60, timedelta(minutes=55), False),
        (60, timedelta(minutes=60), True),
        (2880, timedelta(hours=47), False),
        (2880, timedelta(hours=48), True),
    ],
)
def test_a_source_is_due_when_its_period_has_passed(store, minutes, since, is_due):
    source(store, minutes, last=None if since is None else NOON - since)
    assert due_names() == (["Tedarikçi A"] if is_due else [])


def test_the_sweep_runs_the_due_sources_only(store, feed):
    source(store, 60, name="A")
    source(store, None, name="B")
    source(store, 60, name="C", last=NOON - timedelta(minutes=5))
    result = import_scheduled.sweep(NOON)
    assert result == {"due": 1, "started": 1, "skipped": 0, "errors": 0}
    assert [r.source.name for r in ImportRun.objects.all()] == ["A"]


def test_a_source_with_a_run_going_is_skipped_and_counted(store, feed):
    busy = source(store, 60, name="A")
    ImportRun.objects.create(source=busy, status=ImportRun.Status.RUNNING)
    assert import_scheduled.sweep(NOON) == {
        "due": 1,
        "started": 0,
        "skipped": 1,
        "errors": 0,
    }


def test_one_source_crashing_does_not_stop_the_others(store, feed, monkeypatch, caplog):
    source(store, 60, name="A")
    source(store, 60, name="B")
    real = import_scheduled.run

    def crashing(src, now):
        if src.name == "A":
            msg = f"boom {FEED}"
            raise RuntimeError(msg)
        return real(src, now)

    monkeypatch.setattr(import_scheduled, "run", crashing)
    caplog.set_level(logging.DEBUG)
    result = import_scheduled.sweep(NOON)
    assert result == {"due": 2, "started": 1, "skipped": 0, "errors": 1}
    assert [r.source.name for r in ImportRun.objects.all()] == ["B"]
    assert TOKEN not in caplog.text
    assert "sup.example" not in caplog.text


def test_the_celery_task_runs_the_sweep(store, feed):
    source(store, 60)
    assert fetch_due_sources.apply().get()["started"] == 1


def test_two_sweeps_that_both_saw_a_source_due_fetch_it_once(store, feed):
    source(store, 60)
    first, second = import_scheduled.due(NOON)[0], import_scheduled.due(NOON)[0]
    assert import_scheduled.run(first) is not None
    ImportRun.objects.update(status=ImportRun.Status.DONE)  # no longer "busy"
    assert import_scheduled.run(second) is None
    assert ImportRun.objects.count() == 1


def test_the_sweep_is_on_the_beat_schedule_every_five_minutes():
    entry = settings.CELERY_BEAT_SCHEDULE["fetch-due-import-sources"]
    assert entry["task"] == "store_backend.catalog.tasks.fetch_due_sources"
    assert entry["schedule"].minute == set(range(0, 60, 5))
    assert entry["schedule"].hour == set(range(24))


def test_a_turn_counts_from_the_sweep_not_from_when_its_fetch_began(store, feed):
    # Slow sources ahead in the same sweep must not push this one's next turn back.
    source(store, 5)
    import_scheduled.sweep(NOON)
    assert ImportSource.objects.get().last_scheduled_at == NOON
