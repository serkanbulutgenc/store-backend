# ruff: noqa: PLR2004, F811
"""Fetching a source's file from its address: preview and run, like an upload."""

from __future__ import annotations

from http import HTTPStatus

import pytest
from oscar.apps.catalogue.models import Product

from store_backend.catalog.models import ImportRun
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_xml_import import SOURCES
from store_backend.catalog.tests.test_xml_import import _commit_hooks  # noqa: F401
from store_backend.catalog.tests.test_xml_import import make_source
from store_backend.catalog.tests.test_xml_import import owner  # noqa: F401
from store_backend.catalog.tests.test_xml_import import owner_api  # noqa: F401
from store_backend.catalog.tests.test_xml_import import preview
from store_backend.catalog.tests.test_xml_import import start
from store_backend.catalog.tests.test_xml_import import store  # noqa: F401
from store_backend.services import safe_fetch
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

TOKEN = "s3cr3t-token"  # noqa: S105
FEED = f"https://sup.example/feed.xml?token={TOKEN}"
EMPTY = b"<catalog><products/></catalog>"


class Feed:
    """Stands in for the network: serves bytes (or fails) for any fetch."""

    def __init__(self, monkeypatch):
        self.data = xml_samples.NESTED
        self.error = None
        self.calls = 0
        monkeypatch.setattr(safe_fetch, "fetch", self)

    def __call__(self, url, **options):
        self.calls += 1
        if self.error:
            raise self.error
        return safe_fetch.Fetched(self.data, "application/xml", url)


@pytest.fixture
def feed(monkeypatch):
    return Feed(monkeypatch)


def fetch_preview(api, source):
    return api.client.post(
        f"{SOURCES}/{source.pk}/fetch/preview",
        headers=api.headers,
    )


def fetch_run(api, source, codes):
    return api.client.post(
        f"{SOURCES}/{source.pk}/fetch/runs",
        {"codes": codes},
        headers=api.headers,
    )


def test_a_fetched_preview_is_the_preview_of_an_upload_of_the_same_bytes(
    owner_api,
    store,
    feed,
):
    source = make_source(store, url=FEED)
    uploaded, _ = preview(owner_api, source)
    response = fetch_preview(owner_api, source)
    assert response.status_code == HTTPStatus.OK, response.content
    assert response.json() == uploaded
    assert feed.calls == 1


def test_a_fetched_run_creates_the_ticked_items_like_an_upload(
    owner_api,
    store,
    feed,
    django_capture_on_commit_callbacks,
):
    source = make_source(store, url=FEED)
    with django_capture_on_commit_callbacks(execute=True):
        response = fetch_run(owner_api, source, ["P1"])
    assert response.status_code == HTTPStatus.ACCEPTED, response.content
    run = owner_api.get(f"{SOURCES}/{source.pk}/runs/{response.json()['id']}").json()
    assert run["status"] == "done"
    assert Product.objects.filter(title="Yazlık Elbise").exists()
    assert {r["code"]: r["outcome"] for r in run["results"]}["P1"] == "created"


def test_a_source_without_an_address_cannot_be_fetched(owner_api, store, feed):
    source = make_source(store)
    assert fetch_preview(owner_api, source).status_code == 422
    assert fetch_run(owner_api, source, ["P1"]).status_code == 422
    assert feed.calls == 0


def test_a_failed_fetch_changes_nothing_and_creates_no_run(owner_api, store, feed):
    source = make_source(store, url=FEED)
    feed.error = safe_fetch.FetchError("status", "500")
    for response in (
        fetch_preview(owner_api, source),
        fetch_run(owner_api, source, ["P1"]),
    ):
        assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert TOKEN not in response.content.decode()
        assert "sup.example" not in response.content.decode()
    assert ImportRun.objects.count() == 0
    assert not Product.objects.filter(structure=Product.PARENT).exists()


def test_an_unreadable_fetched_file_is_refused_and_creates_no_run(
    owner_api,
    store,
    feed,
):
    source = make_source(store, url=FEED)
    feed.data = b"<a><b>"
    assert fetch_preview(owner_api, source).status_code == 422
    assert fetch_run(owner_api, source, ["P1"]).status_code == 422
    assert ImportRun.objects.count() == 0


def test_the_safety_brake_applies_to_a_fetched_file_too(owner_api, store, feed):
    source = make_source(store, url=FEED)
    start(owner_api, source, ["P1"])  # P1 is now a known item of the source
    feed.data = EMPTY
    body = fetch_preview(owner_api, source).json()
    assert body["brake"]["tripped"] is True
    response = fetch_run(owner_api, source, ["P1"])
    assert response.status_code == HTTPStatus.ACCEPTED
    run = response.json()
    assert run["status"] == "stopped"
    assert run["stopped_reasons"]


def test_a_member_who_may_not_import_cannot_fetch(api_for, store, feed):
    source = make_source(store, url=FEED)
    outsider = api_for(staff_member("Staff"), enrol=True)
    assert fetch_preview(outsider, source).status_code == HTTPStatus.FORBIDDEN
    assert fetch_run(outsider, source, ["P1"]).status_code == HTTPStatus.FORBIDDEN
    assert ImportRun.objects.count() == 0
