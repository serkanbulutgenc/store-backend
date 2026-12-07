"""Fetching an Import source's file from its address ("fetch now")."""

from __future__ import annotations

import logging

import pytest

from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ImportSource
from store_backend.services import import_sources
from store_backend.services import safe_fetch
from store_backend.services import xml_inspect

pytestmark = pytest.mark.django_db

TOKEN = "s3cr3t-token"  # noqa: S105
FEED = f"https://sup.example/feed.xml?token={TOKEN}"
XML = b"<catalog><product id='1'/></catalog>"


def a_source(url=FEED):
    return ImportSource.objects.create(
        name="Tedarikçi A",
        shape="nested",
        item_path="/catalog/product",
        mapping={},
        url=url,
    )


class Network:
    """Stands in for `safe_fetch.fetch`: records the call, serves bytes or fails."""

    def __init__(self, monkeypatch, *, data=XML, content_type="application/xml"):
        self.calls = []
        self.error = None
        self.data = data
        self.content_type = content_type
        monkeypatch.setattr(safe_fetch, "fetch", self)

    def __call__(self, url, **options):
        self.calls.append((url, options))
        if self.error:
            raise self.error
        return safe_fetch.Fetched(self.data, self.content_type, url)


@pytest.fixture
def network(monkeypatch):
    return Network(monkeypatch)


def test_the_file_comes_from_the_sources_address(network):
    assert import_sources.fetch_file(a_source()) == XML
    assert [url for url, _ in network.calls] == [FEED]


def test_the_fetch_is_limited_in_size_time_and_redirects(network):
    import_sources.fetch_file(a_source())
    options = network.calls[0][1]
    assert options["max_bytes"] == xml_inspect.MAX_BYTES == 20 * 1024 * 1024
    assert options["deadline"] == import_sources.FETCH_DEADLINE == 25  # noqa: PLR2004
    assert options["max_redirects"] == import_sources.FETCH_REDIRECTS == 3  # noqa: PLR2004


@pytest.mark.parametrize(
    "content_type",
    [
        "application/xml",
        "text/xml",
        "application/rss+xml",
        "application/atom+xml",
        "text/plain",
        "application/octet-stream",
    ],
)
def test_the_usual_types_of_an_xml_file_are_accepted(network, content_type):
    import_sources.fetch_file(a_source())
    assert content_type in network.calls[0][1]["allowed_types"]


def test_a_source_without_an_address_cannot_be_fetched(network):
    with pytest.raises(UnprocessableError):
        import_sources.fetch_file(a_source(url=""))
    assert network.calls == []


@pytest.mark.parametrize("code", sorted(safe_fetch.MESSAGES))
def test_a_failed_fetch_says_why_in_turkish_without_the_address(network, code):
    network.error = safe_fetch.FetchError(code)
    with pytest.raises(UnprocessableError) as error:
        import_sources.fetch_file(a_source())
    assert safe_fetch.MESSAGES[code] in error.value.message
    assert TOKEN not in str(error.value.message) + str(error.value.fields)
    assert "sup.example" not in str(error.value.message) + str(error.value.fields)


def test_nothing_in_the_logs_carries_the_address_or_its_token(network, caplog):
    caplog.set_level(logging.DEBUG)
    source = a_source()
    network.error = safe_fetch.FetchError("network")
    with pytest.raises(UnprocessableError):
        import_sources.fetch_file(source)
    network.error = None
    import_sources.fetch_file(source)
    assert TOKEN not in caplog.text
    assert "sup.example" not in caplog.text


def test_an_unexpected_failure_is_reported_without_the_address(network, caplog):
    network.error = RuntimeError(f"boom {FEED}")
    with pytest.raises(UnprocessableError) as error:
        import_sources.fetch_file(a_source())
    assert TOKEN not in str(error.value.message)
    assert TOKEN not in caplog.text


def test_fetching_changes_nothing_on_the_source(network):
    source = a_source()
    network.error = safe_fetch.FetchError("status", "500")
    with pytest.raises(UnprocessableError):
        import_sources.fetch_file(source)
    source.refresh_from_db()
    assert source.url == FEED
    assert ImportSource.objects.count() == 1
