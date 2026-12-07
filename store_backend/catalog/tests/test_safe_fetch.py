# ruff: noqa: PLR2004, E501, EM101, TRY003
"""The guard that fetches a URL on the Owner's behalf: which addresses it may reach."""

from __future__ import annotations

import ipaddress

import pytest

from store_backend.services import safe_fetch


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",  # loopback
        "127.255.255.254",
        "10.0.0.1",  # private
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",  # link-local, the cloud metadata address
        "0.0.0.0",  # noqa: S104 - this is a value to refuse, not an address to bind
        "100.64.0.1",  # carrier-grade NAT
        "192.0.0.1",  # IETF protocol assignments
        "192.0.2.1",  # documentation
        "198.18.0.1",  # benchmarking
        "224.0.0.1",  # multicast
        "239.255.255.250",
        "240.0.0.1",  # reserved
        "255.255.255.255",  # broadcast
        "::1",  # IPv6 loopback
        "::",  # unspecified
        "fe80::1",  # link-local
        "fc00::1",  # unique local
        "fd12:3456::1",
        "ff02::1",  # multicast
        "2001:db8::1",  # documentation
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.1",  # IPv4-mapped private
        "::ffff:169.254.169.254",
        "64:ff9b::7f00:1",  # NAT64 wrapping 127.0.0.1
        "64:ff9b::a00:1",  # NAT64 wrapping 10.0.0.1
        "2002:7f00:1::",  # 6to4 wrapping 127.0.0.1
        "2002:a9fe:a9fe::",  # 6to4 wrapping 169.254.169.254
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
    ],
)
def test_an_internal_or_special_address_is_refused(address):
    assert safe_fetch.is_allowed_address(address) is False


@pytest.mark.parametrize(
    "address",
    ["93.184.216.34", "8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "64:ff9b::808:808"],
)
def test_a_public_address_is_allowed(address):
    assert safe_fetch.is_allowed_address(address) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "localhost",
        "example.com",
        "127.1",
        "0x7f000001",
        "2130706433",
        "1.2.3",
        "::g",
    ],
)
def test_anything_that_is_not_a_plain_address_is_refused(text):
    # Resolvers give canonical addresses; a name or an odd spelling is never trusted.
    assert safe_fetch.is_allowed_address(text) is False


# --- fetching a URL through the guard ------------------------------------------------

PUBLIC = "93.184.216.34"
OTHER_PUBLIC = "8.8.8.8"
JPEG = "image/jpeg"


class FakeResponse:
    def __init__(self, status=200, headers=None, chunks=(b"data",)):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._chunks = list(chunks)
        self.read_chunks = 0
        self.closed = False

    def chunks(self):
        for chunk in self._chunks:
            self.read_chunks += 1
            yield chunk

    def close(self):
        self.closed = True


class World:
    """A resolver, a transport and a clock, all faked, that record what was asked."""

    def __init__(self, hosts=None, pages=None):
        self.hosts = hosts or {}  # name -> addresses
        self.pages = pages or {}  # url -> FakeResponse (or an exception to raise)
        self.connections = []  # (url, ip)
        self.now = 0.0

    def resolve(self, host, port):
        if host in self.hosts:
            return self.hosts[host]
        try:  # an IP literal resolves to itself, as getaddrinfo does
            ipaddress.ip_address(host)
        except ValueError:
            raise OSError("no such host") from None
        return [host]

    def transport(self, url, ip, timeout):
        self.connections.append((url, ip))
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page

    def clock(self):
        return self.now

    def fetch(self, url, **options):
        options.setdefault("max_bytes", 1000)
        options.setdefault("allowed_types", (JPEG,))
        return safe_fetch.fetch(
            url,
            resolver=self.resolve,
            transport=self.transport,
            clock=self.clock,
            **options,
        )


def photo(**headers):
    return FakeResponse(200, {"Content-Type": JPEG, **headers}, [b"jpeg-bytes"])


def redirect(to, status=302):
    return FakeResponse(status, {"Location": to}, [])


def test_a_public_url_is_fetched_from_the_address_that_was_checked():
    world = World({"sup.example": [PUBLIC]}, {"https://sup.example/a.jpg": photo()})
    got = world.fetch("https://sup.example/a.jpg")
    assert (got.data, got.content_type, got.url) == (
        b"jpeg-bytes",
        JPEG,
        "https://sup.example/a.jpg",
    )
    # The connection goes to the checked IP, not to the name, so it cannot be re-pointed.
    assert world.connections == [("https://sup.example/a.jpg", PUBLIC)]


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("ftp://sup.example/a.jpg", "scheme"),
        ("file:///etc/passwd", "scheme"),
        ("gopher://sup.example/", "scheme"),
        ("//sup.example/a.jpg", "scheme"),
        ("sup.example/a.jpg", "scheme"),
        ("https://user:pass@sup.example/a.jpg", "credentials"),
        ("https://user@sup.example/a.jpg", "credentials"),
        ("https://sup.example:8080/a.jpg", "port"),
        ("http://sup.example:22/a.jpg", "port"),
        ("https:///a.jpg", "scheme"),
    ],
)
def test_a_url_that_is_not_plain_web_is_refused_before_any_connection(url, code):
    world = World({"sup.example": [PUBLIC]})
    with pytest.raises(safe_fetch.FetchError) as error:
        world.fetch(url)
    assert error.value.code == code
    assert world.connections == []


def test_the_ordinary_ports_are_allowed_when_written_out():
    pages = {
        "http://sup.example:80/a.jpg": photo(),
        "https://sup.example:443/a.jpg": photo(),
    }
    world = World({"sup.example": [PUBLIC]}, pages)
    world.fetch("http://sup.example:80/a.jpg")
    world.fetch("https://sup.example:443/a.jpg")


@pytest.mark.parametrize(
    "addresses",
    [["10.0.0.5"], ["127.0.0.1"], ["169.254.169.254"], ["::1"], [PUBLIC, "10.0.0.5"]],
)
def test_a_name_that_resolves_to_an_internal_address_is_refused(addresses):
    world = World({"evil.example": addresses})
    with pytest.raises(safe_fetch.FetchError) as error:
        world.fetch("https://evil.example/a.jpg")
    assert error.value.code == "address"
    assert world.connections == []


@pytest.mark.parametrize("url", ["http://127.0.0.1/a.jpg", "http://[::1]/a.jpg"])
def test_an_internal_ip_written_in_the_url_is_refused(url):
    world = World()
    with pytest.raises(safe_fetch.FetchError) as error:
        world.fetch(url)
    assert error.value.code == "address"


def test_a_name_that_does_not_resolve_is_refused():
    with pytest.raises(safe_fetch.FetchError) as error:
        World().fetch("https://nowhere.example/a.jpg")
    assert error.value.code == "dns"


def test_a_redirect_to_a_public_url_is_followed_and_the_final_url_reported():
    pages = {
        "https://a.example/x": redirect("https://b.example/y.jpg"),
        "https://b.example/y.jpg": photo(),
    }
    world = World({"a.example": [PUBLIC], "b.example": [OTHER_PUBLIC]}, pages)
    got = world.fetch("https://a.example/x")
    assert got.url == "https://b.example/y.jpg"
    assert world.connections[1][1] == OTHER_PUBLIC


def test_a_relative_redirect_stays_on_the_same_host():
    pages = {
        "https://a.example/x": redirect("/img/y.jpg", 301),
        "https://a.example/img/y.jpg": photo(),
    }
    world = World({"a.example": [PUBLIC]}, pages)
    assert world.fetch("https://a.example/x").url == "https://a.example/img/y.jpg"


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://internal.example/a.jpg",
        "ftp://b.example/a.jpg",
        "https://user:x@b.example/a.jpg",
    ],
)
def test_a_redirect_into_the_internal_network_is_refused_after_the_first_hop(target):
    pages = {"https://a.example/x": redirect(target)}
    hosts = {
        "a.example": [PUBLIC],
        "internal.example": ["10.1.2.3"],
        "b.example": [PUBLIC],
    }
    world = World(hosts, pages)
    with pytest.raises(safe_fetch.FetchError):
        world.fetch("https://a.example/x")
    assert [c[1] for c in world.connections] == [PUBLIC]  # only the first hop was made


def test_too_many_redirects_are_refused():
    pages = {
        f"https://a.example/{i}": redirect(f"https://a.example/{i + 1}")
        for i in range(10)
    }
    world = World({"a.example": [PUBLIC]}, pages)
    with pytest.raises(safe_fetch.FetchError) as error:
        world.fetch("https://a.example/0")
    assert error.value.code == "redirects"
    assert len(world.connections) == 4  # the first request and three redirects


def test_a_redirect_without_a_target_is_refused():
    pages = {"https://a.example/x": FakeResponse(302, {}, [])}
    with pytest.raises(safe_fetch.FetchError) as error:
        World({"a.example": [PUBLIC]}, pages).fetch("https://a.example/x")
    assert error.value.code == "redirects"


@pytest.mark.parametrize("status", [404, 403, 500, 204])
def test_a_page_that_is_not_ok_is_refused(status):
    pages = {"https://a.example/x": FakeResponse(status, {"Content-Type": JPEG})}
    with pytest.raises(safe_fetch.FetchError) as error:
        World({"a.example": [PUBLIC]}, pages).fetch("https://a.example/x")
    assert error.value.code == "status"


@pytest.mark.parametrize(
    "content_type",
    ["text/html", "application/octet-stream", "image/svg+xml", ""],
)
def test_only_the_allowed_content_types_are_accepted(content_type):
    pages = {"https://a.example/x": FakeResponse(200, {"Content-Type": content_type})}
    with pytest.raises(safe_fetch.FetchError) as error:
        World({"a.example": [PUBLIC]}, pages).fetch("https://a.example/x")
    assert error.value.code == "type"


def test_content_type_parameters_and_case_are_ignored():
    pages = {
        "https://a.example/x": photo(**{"Content-Type": "Image/JPEG; charset=binary"}),
    }
    assert World({"a.example": [PUBLIC]}, pages).fetch("https://a.example/x").data


def test_a_declared_size_over_the_cap_is_refused_without_reading_it():
    page = FakeResponse(
        200,
        {"Content-Type": JPEG, "Content-Length": "5000"},
        [b"x" * 10],
    )
    with pytest.raises(safe_fetch.FetchError) as error:
        World({"a.example": [PUBLIC]}, {"https://a.example/x": page}).fetch(
            "https://a.example/x",
        )
    assert error.value.code == "size"
    assert page.read_chunks == 0
    assert page.closed


def test_a_body_that_outgrows_the_cap_is_cut_off_whatever_it_declared():
    page = FakeResponse(200, {"Content-Type": JPEG}, [b"x" * 400] * 100)
    with pytest.raises(safe_fetch.FetchError) as error:
        World({"a.example": [PUBLIC]}, {"https://a.example/x": page}).fetch(
            "https://a.example/x",
        )
    assert error.value.code == "size"
    assert page.read_chunks <= 3  # stopped just past 1000 bytes, did not drain the rest
    assert page.closed


def test_a_body_exactly_at_the_cap_is_accepted():
    page = FakeResponse(200, {"Content-Type": JPEG}, [b"x" * 500, b"x" * 500])
    got = World({"a.example": [PUBLIC]}, {"https://a.example/x": page}).fetch(
        "https://a.example/x",
    )
    assert len(got.data) == 1000


def test_a_slow_download_runs_out_of_time():
    world = World({"a.example": [PUBLIC]})

    def slow():
        for _ in range(10):
            world.now += 6
            yield b"x"

    page = FakeResponse(200, {"Content-Type": JPEG})
    page.chunks = slow
    world.pages["https://a.example/x"] = page
    with pytest.raises(safe_fetch.FetchError) as error:
        world.fetch("https://a.example/x", deadline=20)
    assert error.value.code == "timeout"
    assert page.closed


@pytest.mark.parametrize("failure", [OSError("refused"), TimeoutError("slow")])
def test_a_network_failure_is_a_fetch_error_not_a_crash(failure):
    world = World({"a.example": [PUBLIC]}, {"https://a.example/x": failure})
    with pytest.raises(safe_fetch.FetchError) as error:
        world.fetch("https://a.example/x")
    assert error.value.code in {"network", "timeout"}


def test_a_space_in_a_url_is_sent_escaped():
    pages = {"https://a.example/my%20photo.jpg": photo()}
    world = World({"a.example": [PUBLIC]}, pages)
    assert world.fetch("https://a.example/my photo.jpg").url == (
        "https://a.example/my%20photo.jpg"
    )
    assert world.connections == [("https://a.example/my%20photo.jpg", PUBLIC)]
