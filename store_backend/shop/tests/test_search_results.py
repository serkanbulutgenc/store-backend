# ruff: noqa: PLR2004
"""Text search on the results page with Elasticsearch (store-infra#197), against a real
one. What Postgres alone matches is covered by `catalog/tests/test_search.py`."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

import pytest

from store_backend.catalog.models import ProductStatus
from store_backend.services import browse
from store_backend.services import catalog
from store_backend.services import stock
from store_backend.services import suggestions
from store_backend.shop import tasks
from store_backend.shop.tests.test_suggestions import elasticsearch  # noqa: F401
from store_backend.shop.tests.test_suggestions import make
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

URL = "/api/store/products"


def listing(client, q, **params):
    response = client.get(URL, {"q": q, "sort": "relevance", **params})
    assert response.status_code == HTTPStatus.OK, response.content
    return response.json()


def found(client, q, **params):
    return [card["title"] for card in listing(client, q, **params)["items"]]


def test_a_misspelling_that_is_suggested_also_finds_the_product(client):
    make("Keten Elbise")
    make("Deri Çanta")
    tasks.refresh_suggestions()

    assert found(client, "elbsie") == ["Keten Elbise"]


def test_engine_matches_come_first_then_what_only_postgres_finds(client):
    # Every word, but apart and out of order: weak for Postgres, a match for the engine.
    make("Mavi Uzun Kollu Salaş Elbise Pamuklu Keten")
    make("Keten Elbise")  # no "mavi": only Postgres's similarity finds it
    tasks.refresh_suggestions()

    assert found(client, "keten elbise mavi") == [
        "Mavi Uzun Kollu Salaş Elbise Pamuklu Keten",
        "Keten Elbise",
    ]


def test_total_pages_and_facets_cover_both_kinds_of_match(client, monkeypatch):
    monkeypatch.setattr(browse, "PAGE_SIZE", 1)
    red = catalog.create_colour("Kırmızı", "#ff0000")
    blue = catalog.create_colour("Lacivert", "#000080")
    # The misspelling leaves the first to the engine alone; "mavii" is in no word of
    # the second, which only Postgres's similarity finds.
    make("Mavi Uzun Kollu Salaş Elbise Pamuklu Keten", colour=red)
    make("Keten Elbise", colour=blue)
    tasks.refresh_suggestions()

    pages = [listing(client, "keten elbise mavii", page=n) for n in (1, 2)]

    assert [p["total"] for p in pages] == [2, 2]
    assert [p["items"][0]["title"] for p in pages] == [
        "Mavi Uzun Kollu Salaş Elbise Pamuklu Keten",
        "Keten Elbise",
    ]
    assert {(c["name"], c["count"]) for c in pages[0]["facets"]["colours"]} == {
        ("Kırmızı", 1),
        ("Lacivert", 1),
    }


def test_filters_and_facets_include_what_only_the_engine_finds(client):
    red = catalog.create_colour("Kırmızı", "#ff0000")
    make("Keten Elbise", colour=red)
    make("Saten Elbise")
    tasks.refresh_suggestions()

    page = listing(client, "elbsie", colour=red.pk)

    assert [i["title"] for i in page["items"]] == ["Keten Elbise"]
    assert page["total"] == 1
    # A colour's count ignores the colour chosen.
    assert {(c["name"], c["count"]) for c in page["facets"]["colours"]} == {
        ("Kırmızı", 1),
        ("Siyah", 1),
    }


def test_sold_out_products_come_last_by_current_stock(client):
    make("Keten Elbise")
    make("Saten Elbise")
    newest = make("Deri Elbise")
    tasks.refresh_suggestions()
    # Sold out since the refresh, so the engine still ranks it first.
    variant = newest.children.get()
    stock.adjust(staff_member("Owner"), variant, delta=-3, reason="Sayım")

    assert found(client, "elbsie", in_stock="false") == [
        "Saten Elbise",
        "Keten Elbise",
        "Deri Elbise",
    ]


def test_another_sort_orders_engine_matches_its_own_way(client):
    make("Saten Elbise")
    make("Deri Elbise")
    make("Keten Elbise")
    tasks.refresh_suggestions()

    assert found(client, "elbsie", sort="name_asc") == [
        "Deri Elbise",
        "Keten Elbise",
        "Saten Elbise",
    ]


def test_only_so_many_engine_matches_are_taken(client, monkeypatch):
    monkeypatch.setattr(suggestions, "MAX_MATCHES", 2)
    for name in ("Keten Elbise", "Saten Elbise", "Deri Elbise"):
        make(name)
    tasks.refresh_suggestions()

    assert found(client, "elbsie") == ["Deri Elbise", "Saten Elbise"]


# --- an index behind the shop ----------------------------------------------------


@pytest.mark.parametrize("status", [ProductStatus.DRAFT, ProductStatus.ARCHIVED])
def test_a_product_unpublished_since_the_refresh_stays_hidden(client, status):
    product = make("Keten Elbise")
    tasks.refresh_suggestions()
    assert found(client, "elbsie") == ["Keten Elbise"]
    catalog.set_status(product, status)

    assert found(client, "elbsie") == []
    assert found(client, "keten") == []


def test_new_and_renamed_products_are_found_before_the_next_refresh(client):
    product = make("Keten Elbise")
    tasks.refresh_suggestions()

    make("Deri Çanta")
    catalog.update_product(None, product, title="Triko Kazak")

    assert found(client, "çanta") == ["Deri Çanta"]
    assert found(client, "kazak") == ["Triko Kazak"]


# --- without Elasticsearch -------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["", "http://127.0.0.1:1", "elasticsearch:9200", None],
    ids=["off", "unreachable", "no-scheme", "not-indexed"],
)
def test_without_elasticsearch_postgres_answers_alone(client, settings, url, caplog):
    make("Gizli Elbise")
    if url is not None:  # None: running, but never refreshed
        settings.ELASTICSEARCH_URL = url

    assert found(client, "gizli") == ["Gizli Elbise"]
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert "gizli" not in caplog.text


# --- query rules -----------------------------------------------------------------


@pytest.mark.parametrize(
    "q",
    [
        '"elbsie"',  # a quoted phrase
        "elbsie -siyah",  # an excluded word
        " ".join(["elbsie"] * 11),  # more words than are read
        "elbsie" + " " * 95 + "elbsie",  # more characters than are read
    ],
    ids=["quote", "minus", "eleven-words", "over-100-characters"],
)
def test_a_query_the_engine_would_misread_is_left_to_postgres(client, q):
    make("Keten Elbise")
    tasks.refresh_suggestions()

    assert found(client, q) == []


@pytest.mark.parametrize(
    "q",
    [
        "keten - elbsie",  # a dash on its own is not a `-word`
        "keten-elbsie",  # nor does a hyphen inside a word
        " ".join(["elbsie"] * 10),
    ],
    ids=["lone-dash", "hyphen", "ten-words"],
)
def test_other_queries_still_use_the_engine(client, q):
    make("Keten Elbise")
    tasks.refresh_suggestions()

    assert found(client, q) == ["Keten Elbise"]


def test_a_server_that_does_not_answer_is_given_up_on_quickly(client, settings):
    make("Keten Elbise")
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        settings.ELASTICSEARCH_URL = f"http://127.0.0.1:{silent.getsockname()[1]}"
        started = time.monotonic()
        titles = found(client, "keten")

    assert titles == ["Keten Elbise"]
    assert 0.9 < time.monotonic() - started < 3


@pytest.fixture
def failing_server(settings):
    """A stand-in server that answers every request with the status the test sets, and
    quotes the request back in its reason, as Elasticsearch can."""
    reply = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            asked = self.rfile.read(int(self.headers["content-length"])).decode()
            body = json.dumps(
                {"error": {"type": "some_exception", "reason": asked}},
            ).encode()
            self.send_response(reply["status"])
            self.send_header("X-Elastic-Product", "Elasticsearch")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings.ELASTICSEARCH_URL = f"http://127.0.0.1:{server.server_port}"
    yield reply
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("status", [404, 429, 500, 503])
def test_a_busy_or_broken_server_leaves_postgres_to_answer(
    client,
    failing_server,
    status,
    caplog,
):
    failing_server["status"] = status
    make("Gizli Elbise")

    assert found(client, "gizli") == ["Gizli Elbise"]
    assert "some_exception" in caplog.text
    assert "gizli" not in caplog.text


def test_a_request_the_server_calls_wrong_is_not_hidden(client, failing_server):
    failing_server["status"] = 400

    response = client.get(URL, {"q": "keten"})

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
