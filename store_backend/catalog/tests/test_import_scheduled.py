# ruff: noqa: F811
"""A scheduled fetch: the file is read and re-imported on its own, updates only."""

from __future__ import annotations

from decimal import Decimal

import pytest
from oscar.apps.catalogue.models import Product

from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ImportRun
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_xml_import import _commit_hooks  # noqa: F401
from store_backend.catalog.tests.test_xml_import import draft
from store_backend.catalog.tests.test_xml_import import edit
from store_backend.catalog.tests.test_xml_import import first_import
from store_backend.catalog.tests.test_xml_import import make_source
from store_backend.catalog.tests.test_xml_import import owner  # noqa: F401
from store_backend.catalog.tests.test_xml_import import owner_api  # noqa: F401
from store_backend.catalog.tests.test_xml_import import store  # noqa: F401
from store_backend.services import audit
from store_backend.services import import_scheduled
from store_backend.services import safe_fetch
from store_backend.services import xml_import_apply
from store_backend.staff.models import AuditEntry

pytestmark = pytest.mark.django_db

TOKEN = "s3cr3t-token"  # noqa: S105
FEED = f"https://sup.example/feed.xml?token={TOKEN}"
NEW_PRODUCT = """<product id="P3"><title>Yeni Etek</title>
  <category>Kadın &gt; Elbise</category><price currency="TRY">99.00</price>
  <variants><variant sku="P3-K-M"><colour>Kırmızı</colour><size>M</size>
  <stock>1</stock></variant></variants></product>""".encode()


class Feed:
    def __init__(self, monkeypatch, data=xml_samples.NESTED):
        self.data = data
        self.error = None
        monkeypatch.setattr(safe_fetch, "fetch", self)

    def __call__(self, url, **options):
        if self.error:
            raise self.error
        return safe_fetch.Fetched(self.data, "application/xml", url)


@pytest.fixture
def feed(monkeypatch):
    return Feed(monkeypatch)


@pytest.fixture
def known(owner_api, store, feed):
    """A source whose two items were imported once, with an address."""
    source = make_source(store, url=FEED, fetch_every_minutes=1440)
    first_import(owner_api, source)
    return source


def scheduled(source, commit):
    with commit(execute=True):
        run = import_scheduled.run(source)
    run.refresh_from_db()
    return run


def test_a_scheduled_run_applies_the_updates_the_overwrite_rules_allow(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    feed.data = edit(xml_samples.NESTED, "199.90", "210.00")
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert run.trigger == ImportRun.Trigger.SCHEDULED
    assert run.created_by is None
    assert run.status == ImportRun.Status.DONE
    assert [(r["code"], r["outcome"]) for r in run.results] == [("P1", "updated")]
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("210.00")


def test_the_overwrite_rules_of_the_source_still_decide_what_changes(
    owner_api,
    store,
    feed,
    django_capture_on_commit_callbacks,
):
    source = make_source(store, url=FEED, overwrite=["stock"])
    first_import(owner_api, source)
    feed.data = edit(xml_samples.NESTED, "199.90", "210.00")
    run = scheduled(source, django_capture_on_commit_callbacks)
    assert run.results == []
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")


def test_a_new_item_in_the_file_is_not_created_but_waits_for_review(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    feed.data = xml_samples.NESTED.replace(b"</products>", NEW_PRODUCT + b"</products>")
    before = Product.objects.count()
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert Product.objects.count() == before
    assert run.waiting == 1
    assert run.status == ImportRun.Status.DONE
    assert [r["code"] for r in run.results] == []


def test_the_same_file_again_makes_a_quiet_run(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert run.status == ImportRun.Status.DONE
    assert (run.total, run.waiting, run.results) == (0, 0, [])


def test_the_safety_brake_stops_a_scheduled_run_and_changes_nothing(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    feed.data = edit(xml_samples.NESTED, "199.90", "50.00")
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert run.status == ImportRun.Status.STOPPED
    assert run.trigger == ImportRun.Trigger.SCHEDULED
    assert run.stopped_reasons
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")


@pytest.mark.parametrize("code", sorted(safe_fetch.MESSAGES))
def test_a_failed_fetch_is_a_failed_run_with_its_reason_and_changes_nothing(
    known,
    feed,
    django_capture_on_commit_callbacks,
    code,
):
    feed.error = safe_fetch.FetchError(code)
    before = Product.objects.count()
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert run.status == ImportRun.Status.FAILED
    assert run.trigger == ImportRun.Trigger.SCHEDULED
    assert run.finished_at is not None
    assert safe_fetch.MESSAGES[code] in run.stopped_reasons[0]
    assert TOKEN not in str(run.stopped_reasons)
    assert "sup.example" not in str(run.stopped_reasons)
    assert Product.objects.count() == before


def test_an_unreadable_file_is_a_failed_run_too(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    feed.data = b"<a><b>"
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert run.status == ImportRun.Status.FAILED
    assert run.stopped_reasons


def test_the_start_of_the_last_scheduled_fetch_is_kept(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    assert known.last_scheduled_at is None
    feed.error = safe_fetch.FetchError("network")
    run = scheduled(known, django_capture_on_commit_callbacks)
    known.refresh_from_db()
    assert known.last_scheduled_at is not None
    assert known.last_scheduled_at <= run.created_at


def test_the_audit_log_names_no_actor_for_a_scheduled_run(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    feed.data = edit(xml_samples.NESTED, "199.90", "210.00")
    scheduled(known, django_capture_on_commit_callbacks)
    entry = AuditEntry.objects.filter(
        action=audit.Action.CATALOGUE_IMPORT.value,
    ).latest("pk")
    assert entry.actor is None
    assert "sup.example" not in str(entry.after) + entry.summary


def test_a_manual_run_is_marked_manual(owner_api, store, feed):
    source = make_source(store, url=FEED)
    run = first_import(owner_api, source)
    assert run["id"]
    assert ImportRun.objects.get(pk=run["id"]).trigger == ImportRun.Trigger.MANUAL
    assert ImportRun.objects.get(pk=run["id"]).waiting == 0


# --- history: fetching every few minutes must not fill the Audit log or the runs ------


def logged():
    return AuditEntry.objects.filter(action=audit.Action.CATALOGUE_IMPORT).count()


def test_a_run_that_changes_nothing_is_not_logged_but_one_that_does_is(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    before = logged()
    scheduled(known, django_capture_on_commit_callbacks)
    assert logged() == before
    feed.data = edit(xml_samples.NESTED, "199.90", "210.00")
    scheduled(known, django_capture_on_commit_callbacks)
    assert logged() == before + 1


def test_a_failure_is_logged_when_it_starts_not_on_every_retry(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    before = logged()
    feed.error = safe_fetch.FetchError("network")
    scheduled(known, django_capture_on_commit_callbacks)
    scheduled(known, django_capture_on_commit_callbacks)
    assert logged() == before + 1
    feed.error = None
    scheduled(known, django_capture_on_commit_callbacks)  # it works again
    feed.error = safe_fetch.FetchError("network")
    scheduled(known, django_capture_on_commit_callbacks)
    assert logged() == before + 2


def test_a_stop_by_the_brake_is_logged_when_it_starts_only(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    before = logged()
    feed.data = edit(xml_samples.NESTED, "199.90", "50.00")
    first = scheduled(known, django_capture_on_commit_callbacks)
    second = scheduled(known, django_capture_on_commit_callbacks)
    assert first.status == second.status == ImportRun.Status.STOPPED
    assert logged() == before + 1


def test_only_the_latest_twenty_scheduled_runs_without_a_change_are_kept(
    known,
    feed,
    django_capture_on_commit_callbacks,
):
    def old(**fields):
        fields = {
            "trigger": ImportRun.Trigger.SCHEDULED,
            "status": ImportRun.Status.DONE,
            **fields,
        }
        return ImportRun.objects.create(source=known, **fields).pk

    changed = old(results=[{"code": "P1", "outcome": "updated"}])
    by_hand = old(trigger=ImportRun.Trigger.MANUAL)
    quiet = [old() for _ in range(15)]
    quiet += [old(status=ImportRun.Status.FAILED) for _ in range(10)]

    latest = scheduled(known, django_capture_on_commit_callbacks)

    left = set(known.runs.values_list("pk", flat=True))
    assert {changed, by_hand, latest.pk} <= left
    assert left & set(quiet) == set(quiet[-19:])


def test_an_item_that_keeps_failing_is_logged_once(
    known,
    feed,
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    def failing(*args):
        msg = "Olmadı."
        raise UnprocessableError(msg)

    monkeypatch.setattr(xml_import_apply, "_create", failing)
    feed.data = edit(xml_samples.NESTED, "199.90", "210.00")
    before = logged()
    run = scheduled(known, django_capture_on_commit_callbacks)
    assert [r["outcome"] for r in run.results] == ["failed"]
    scheduled(known, django_capture_on_commit_callbacks)
    assert logged() == before + 1
