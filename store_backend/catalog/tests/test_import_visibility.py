# ruff: noqa: E501, F811, PLR2004
"""Each run's result is visible, and a stopped or failed run is flagged on the Dashboard."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus

import pytest
from django.utils import timezone

from store_backend.catalog.models import ImportRun
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_import_scheduled import FEED
from store_backend.catalog.tests.test_import_scheduled import NEW_PRODUCT
from store_backend.catalog.tests.test_import_scheduled import TOKEN
from store_backend.catalog.tests.test_import_scheduled import Feed
from store_backend.catalog.tests.test_xml_import import HOME
from store_backend.catalog.tests.test_xml_import import SOURCES
from store_backend.catalog.tests.test_xml_import import _commit_hooks  # noqa: F401
from store_backend.catalog.tests.test_xml_import import edit
from store_backend.catalog.tests.test_xml_import import first_import
from store_backend.catalog.tests.test_xml_import import make_source
from store_backend.catalog.tests.test_xml_import import owner  # noqa: F401
from store_backend.catalog.tests.test_xml_import import owner_api  # noqa: F401
from store_backend.catalog.tests.test_xml_import import store  # noqa: F401
from store_backend.catalog.tests.test_xml_import import update_run
from store_backend.services import import_scheduled
from store_backend.services import safe_fetch
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def feed(monkeypatch):
    return Feed(monkeypatch)


@pytest.fixture
def source(owner_api, store, feed):
    made = make_source(store, url=FEED, fetch_every_minutes=1440)
    first_import(owner_api, made)
    return made


@pytest.fixture
def sched(source, django_capture_on_commit_callbacks):
    def go():
        with django_capture_on_commit_callbacks(execute=True):
            run = import_scheduled.run(source)
        run.refresh_from_db()
        return run

    return go


def stops(api):
    return api.get(HOME).json()["import_stops"]


def detail(api, source):
    return api.get(f"{SOURCES}/{source.pk}").json()


# --- the Dashboard flag --------------------------------------------------------------


def test_a_stopped_scheduled_run_is_flagged_with_its_reasons(
    owner_api,
    source,
    feed,
    sched,
):
    feed.data = edit(xml_samples.NESTED, "199.90", "50.00")
    run = sched()
    row = stops(owner_api)["rows"][0]
    assert (row["source"], row["run_id"], row["status"], row["trigger"]) == (
        "Tedarikçi A",
        run.pk,
        "stopped",
        "scheduled",
    )
    assert row["reasons"]


def test_a_failed_scheduled_fetch_is_flagged_with_the_reason_and_no_address(
    owner_api,
    source,
    feed,
    sched,
):
    feed.error = safe_fetch.FetchError("status", "500")
    sched()
    stops_now = stops(owner_api)
    assert stops_now["count"] == 1
    row = stops_now["rows"][0]
    assert (row["status"], row["trigger"]) == ("failed", "scheduled")
    assert safe_fetch.MESSAGES["status"] in row["reasons"][0]
    assert TOKEN not in str(stops_now)
    assert "sup.example" not in str(stops_now)


def test_a_manual_run_that_failed_is_flagged_too(owner_api, source):
    ImportRun.objects.create(
        source=source,
        status=ImportRun.Status.FAILED,
        finished_at=timezone.now(),
    )
    row = stops(owner_api)["rows"][0]
    assert (row["status"], row["trigger"]) == ("failed", "manual")
    assert row["reasons"] == ["İçe aktarma tamamlanamadı."]


def test_a_later_good_run_clears_the_flag(owner_api, source, feed, sched):
    feed.error = safe_fetch.FetchError("network")
    sched()
    assert stops(owner_api)["count"] == 1
    feed.error = None
    ImportRun.objects.filter(source=source).update(
        created_at=timezone.now() - timedelta(hours=1),
    )
    assert sched().status == ImportRun.Status.DONE
    assert stops(owner_api)["rows"] == []


def test_a_run_that_finished_well_is_not_flagged(owner_api, source, sched):
    sched()
    assert stops(owner_api)["rows"] == []


def test_a_member_who_cannot_import_does_not_see_the_flag(
    owner_api,
    api_for,
    source,
    feed,
    sched,
):
    feed.error = safe_fetch.FetchError("network")
    sched()
    assert api_for(staff_member("Staff")).get(HOME).json().get("import_stops") is None


# --- each run's result ---------------------------------------------------------------


def test_a_source_has_no_scheduled_run_until_one_has_happened(owner_api, source):
    body = detail(owner_api, source)
    assert body["last_scheduled_run"] is None
    assert body["waiting_new"] == 0


def test_the_last_scheduled_run_is_summarised_on_the_source(
    owner_api,
    source,
    feed,
    sched,
):
    feed.data = edit(xml_samples.NESTED, "199.90", "210.00")
    run = sched()
    last = detail(owner_api, source)["last_scheduled_run"]
    assert (last["id"], last["status"], last["trigger"]) == (
        run.pk,
        "done",
        "scheduled",
    )
    assert last["counts"] == {"updated": 1}
    assert last["waiting"] == 0
    assert last["reasons"] == []
    assert last["finished_at"] is not None


def test_a_manual_run_is_not_the_last_scheduled_run(owner_api, source):
    assert (
        detail(owner_api, source)["last_scheduled_run"] is None
    )  # the first import was manual


def test_new_items_wait_for_review_until_a_later_run(owner_api, source, feed, sched):
    feed.data = xml_samples.NESTED.replace(b"</products>", NEW_PRODUCT + b"</products>")
    sched()
    assert detail(owner_api, source)["waiting_new"] == 1
    assert detail(owner_api, source)["last_scheduled_run"]["waiting"] == 1
    # The Owner then imports by hand: what waited has been dealt with.
    ImportRun.objects.filter(source=source).update(
        created_at=timezone.now() - timedelta(hours=1),
    )
    update_run(owner_api, source, xml_samples.NESTED, [])
    assert detail(owner_api, source)["waiting_new"] == 0


def test_the_runs_of_a_source_are_listed_newest_first_without_their_bodies(
    owner_api,
    source,
    feed,
    sched,
):
    feed.error = safe_fetch.FetchError("network")
    failed = sched()
    rows = owner_api.get(f"{SOURCES}/{source.pk}/runs").json()
    assert [r["trigger"] for r in rows] == ["scheduled", "manual"]
    assert rows[0]["id"] == failed.pk
    assert rows[0]["status"] == "failed"
    assert rows[1]["counts"] == {"created": 2}
    for row in rows:
        assert not {"results", "payload", "photo_jobs"} & set(row)
    assert TOKEN not in str(rows)


def test_only_the_latest_twenty_runs_are_listed(owner_api, source):
    for _ in range(25):
        ImportRun.objects.create(source=source, status=ImportRun.Status.DONE)
    assert len(owner_api.get(f"{SOURCES}/{source.pk}/runs").json()) == 20


def test_a_run_report_says_how_it_started_and_what_waits(
    owner_api,
    source,
    feed,
    sched,
):
    feed.data = xml_samples.NESTED.replace(b"</products>", NEW_PRODUCT + b"</products>")
    run = sched()
    body = owner_api.get(f"{SOURCES}/{source.pk}/runs/{run.pk}").json()
    assert (body["trigger"], body["waiting"]) == ("scheduled", 1)


def test_the_run_list_needs_the_import_permission_and_a_real_source(
    owner_api,
    api_for,
    source,
):
    assert (
        api_for(staff_member("Staff")).get(f"{SOURCES}/{source.pk}/runs").status_code
        == HTTPStatus.FORBIDDEN
    )
    assert owner_api.get(f"{SOURCES}/999999/runs").status_code == HTTPStatus.NOT_FOUND
