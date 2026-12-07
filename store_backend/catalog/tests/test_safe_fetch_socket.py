# ruff: noqa: PLR2004
"""The guard over real sockets: a local server stands in for the supplier's.

The server is on 127.0.0.1, which the guard must refuse, so tests that want it to answer
turn the address policy off for that one test and the port check is pointed at the
server's port. A test that leaves the policy on proves the guard never even connects.
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

import pytest

from store_backend.services import safe_fetch

JPEG = "image/jpeg"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        if self.path == "/photo":
            self._send(200, JPEG, b"jpeg-bytes")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/photo")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/html":
            self._send(200, "text/html", b"<p>no</p>")
        elif self.path == "/slow":
            time.sleep(1.5)
            self._send(200, JPEG, b"late")
        elif self.path == "/big":
            self.send_response(200)
            self.send_header("Content-Type", JPEG)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b"x" * 65536)
            except OSError:
                pass
        else:
            self._send(404, "text/plain", b"")

    def _send(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.requests = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def port(server, monkeypatch):
    """Let the server's port pass the port check (the policy still refuses it)."""
    number = server.server_address[1]
    monkeypatch.setitem(safe_fetch.PORTS, "http", number)
    return number


@pytest.fixture
def open_policy(monkeypatch):
    monkeypatch.setattr(safe_fetch, "is_allowed_address", lambda _address: True)


def get(url, **options):
    options.setdefault("max_bytes", 1000)
    options.setdefault("allowed_types", (JPEG,))
    return safe_fetch.fetch(url, **options)


def test_the_guard_never_connects_to_a_loopback_server(server, port):
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://127.0.0.1:{port}/photo")
    assert error.value.code == "address"
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://localhost:{port}/photo")
    assert error.value.code == "address"
    assert server.requests == []


def test_with_the_policy_open_a_photo_is_fetched_over_a_real_socket(
    server,
    port,
    open_policy,
):
    got = get(f"http://127.0.0.1:{port}/photo")
    assert (got.data, got.content_type) == (b"jpeg-bytes", JPEG)
    assert got.url == f"http://127.0.0.1:{port}/photo"


def test_the_request_names_the_host_and_asks_for_no_compression(
    server,
    port,
    open_policy,
):
    get(f"http://127.0.0.1:{port}/photo")
    headers = {k.lower(): v for k, v in server.requests[0][1].items()}
    # The test makes the server port the scheme's own, so no port is written, as for 80.
    assert headers["host"] == "127.0.0.1"
    assert headers["accept-encoding"] == "identity"
    assert headers["connection"] == "close"
    assert "cookie" not in headers
    assert "authorization" not in headers


def test_the_connection_goes_to_the_checked_ip_whatever_the_name_says(server, port):
    # DNS rebinding: the name may point anywhere later; the checked IP is what is used.
    response = safe_fetch._transport(  # noqa: SLF001
        f"http://supplier.example:{port}/photo",
        "127.0.0.1",
        5,
    )
    try:
        assert response.status == 200
        assert b"".join(response.chunks()) == b"jpeg-bytes"
    finally:
        response.close()
    headers = {k.lower(): v for k, v in server.requests[0][1].items()}
    assert headers["host"] == "supplier.example"


def test_a_redirect_is_followed_over_real_sockets(server, port, open_policy):
    got = get(f"http://127.0.0.1:{port}/redirect")
    assert got.data == b"jpeg-bytes"
    assert [path for path, _ in server.requests] == ["/redirect", "/photo"]


def test_a_wrong_type_is_refused(server, port, open_policy):
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://127.0.0.1:{port}/html")
    assert error.value.code == "type"


def test_a_missing_page_is_refused(server, port, open_policy):
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://127.0.0.1:{port}/nothing")
    assert error.value.code == "status"


def test_an_endless_body_is_cut_off_at_the_cap(server, port, open_policy):
    started = time.monotonic()
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://127.0.0.1:{port}/big", max_bytes=100_000)
    assert error.value.code == "size"
    assert time.monotonic() - started < 5


def test_a_server_that_answers_too_slowly_times_out(server, port, open_policy):
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://127.0.0.1:{port}/slow", deadline=0.5)
    assert error.value.code == "timeout"


def test_a_closed_port_is_a_network_error(server, port, open_policy):
    server.shutdown()
    server.server_close()
    with pytest.raises(safe_fetch.FetchError) as error:
        get(f"http://127.0.0.1:{port}/photo")
    assert error.value.code == "network"
