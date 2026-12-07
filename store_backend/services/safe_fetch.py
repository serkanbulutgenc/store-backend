# ruff: noqa: EM101
"""Fetching a URL on the Owner's behalf without reaching the server's own network.

The worker sits on the internal data network, so a URL in a supplier file must never be
able to point at it: a private address, the cloud metadata address, loopback, or a name
that resolves to one (also after a redirect). `is_allowed_address` is the policy: only a
plain, globally routable address passes.

`fetch` applies it to every hop: plain http(s) on port 80 or 443 with no credentials, a
name whose every address is allowed, a connection made to that checked address (so the
name cannot be re-pointed in between), at most three redirects each checked again, only
the wanted content types, a size cap that is enforced while reading, and an overall
deadline. Every refusal is a `FetchError` with a code and a Turkish message, so a caller
can report it and carry on.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urljoin
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable
    from collections.abc import Iterator
    from collections.abc import Mapping
    from typing import Protocol
    from urllib.parse import SplitResult

    class Response(Protocol):
        status: int
        headers: Mapping[str, str]  # lower-case names

        def chunks(self) -> Iterator[bytes]: ...
        def close(self) -> None: ...


MAX_REDIRECTS = 3
CHUNK = 64 * 1024
USER_AGENT = "StoreImport/1.0"
CONNECT_TIMEOUT = 10.0
DEADLINE = 20.0
PORTS = {"http": 80, "https": 443}
_REDIRECTS = {301, 302, 303, 307, 308}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

MESSAGES = {
    "scheme": "Adres geçerli bir http(s) bağlantısı değil.",
    "credentials": "Adreste kullanıcı adı ya da parola olamaz.",
    "port": "Yalnızca 80 ve 443 numaralı bağlantı noktaları kullanılabilir.",
    "dns": "Adres çözülemedi.",
    "address": "Adres mağazanın iç ağına ya da özel bir ağa çıkıyor; reddedildi.",
    "redirects": "Çok fazla ya da geçersiz yönlendirme.",
    "status": "Sunucu dosyayı vermedi",
    "type": "Dosya türü kabul edilmiyor.",
    "size": "Dosya çok büyük.",
    "timeout": "İndirme zaman aşımına uğradı.",
    "network": "Bağlantı kurulamadı.",
}


class FetchError(Exception):
    """A URL that was refused or could not be fetched; `code` says why."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.message = f"{MESSAGES[code]}{f' ({detail})' if detail else ''}"
        super().__init__(self.message)


@dataclass(frozen=True)
class Fetched:
    data: bytes
    content_type: str
    url: str  # the address the data came from, after redirects


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_TEREDO = ipaddress.ip_network("2001::/32")


def _embedded(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 one wraps (mapped, 6to4 or NAT64), if any."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def is_allowed_address(address: str) -> bool:
    """True only for a plain, globally routable IP; a wrapped IPv4 is judged as itself.

    A name, a short or numeric spelling (`127.1`, `0x7f000001`) or anything else that is
    not a canonical address is refused: resolvers return canonical addresses.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _TEREDO:
            return False
        inner = _embedded(ip)
        if inner is not None:
            return is_allowed_address(str(inner))
    if ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_link_local:
        return False
    return ip.is_global


def _resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class _Connection(http.client.HTTPConnection):
    """An HTTP(S) connection made to one already-checked IP, not to the name.

    The name only goes into the Host header and, for https, the TLS server name and
    certificate check, so a name that resolves differently later changes nothing.
    """

    def __init__(
        self,
        host: str,
        port: int,
        ip: str,
        timeout: float,
        *,
        tls: bool,
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._ip = ip
        self._tls = tls

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), timeout=self.timeout)
        if self._tls:
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=self.host)
        self.sock = sock


class _Reply:
    """A response as `fetch` reads it: status, lower-case headers, body chunks."""

    def __init__(
        self,
        connection: _Connection,
        response: http.client.HTTPResponse,
    ) -> None:
        self._connection = connection
        self._response = response
        self.status = response.status
        self.headers = {k.lower(): v for k, v in response.getheaders()}

    def chunks(self) -> Iterator[bytes]:
        while chunk := self._response.read(CHUNK):
            yield chunk

    def close(self) -> None:
        self._response.close()
        self._connection.close()


def _transport(url: str, ip: str, timeout: float) -> Response:
    parts = urlsplit(url)
    tls = parts.scheme == "https"
    host = parts.hostname or ""
    port = parts.port or PORTS[parts.scheme]
    connection = _Connection(host, port, ip, timeout, tls=tls)
    target = parts.path or "/"
    if parts.query:
        target += f"?{parts.query}"
    try:
        # Host carries the port only when it is not the scheme's own, as a browser does.
        shown = host if port == PORTS[parts.scheme] else f"{host}:{port}"
        if ":" in host:
            shown = f"[{host}]" if port == PORTS[parts.scheme] else f"[{host}]:{port}"
        connection.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
        connection.putheader("Host", shown)
        connection.putheader("User-Agent", USER_AGENT)
        connection.putheader("Accept", "*/*")
        connection.putheader("Accept-Encoding", "identity")
        connection.putheader("Connection", "close")
        connection.endheaders()
        return _Reply(connection, connection.getresponse())
    except BaseException:
        connection.close()
        raise


def check_url(url: str) -> tuple[str, SplitResult]:
    """The rules a URL must meet before anything is looked up (no network involved).

    Returns the URL with its spaces escaped, and its parts, or a FetchError. A source
    can be checked with this when it is saved; `fetch` checks again at every hop.
    """
    url = url.strip().replace(" ", "%20")
    if _CONTROL.search(url):
        raise FetchError("scheme")
    parts = urlsplit(url)
    if parts.scheme not in PORTS or not parts.hostname:
        raise FetchError("scheme")
    if "@" in parts.netloc:
        raise FetchError("credentials")
    try:
        port = parts.port
    except ValueError:
        raise FetchError("port") from None
    if port is not None and port != PORTS[parts.scheme]:
        raise FetchError("port")
    return url, parts


def _checked(
    url: str,
    resolver: Callable[[str, int], Iterable[str]],
) -> tuple[str, str]:
    """The address to connect to for `url` and the URL as sent, or a FetchError."""
    url, parts = check_url(url)
    try:
        addresses = list(resolver(parts.hostname, parts.port or PORTS[parts.scheme]))
    except OSError:
        raise FetchError("dns") from None
    if not addresses:
        raise FetchError("dns")
    if not all(is_allowed_address(a) for a in addresses):
        raise FetchError("address")
    return addresses[0], url


def fetch(  # noqa: PLR0913
    url: str,
    *,
    max_bytes: int,
    allowed_types: Iterable[str],
    deadline: float = DEADLINE,
    max_redirects: int = MAX_REDIRECTS,
    resolver: Callable[[str, int], Iterable[str]] = _resolve,
    transport: Callable[[str, str, float], Response] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Fetched:
    """Download `url` through the guard, or raise a FetchError."""
    send = transport or _transport
    wanted = {t.lower() for t in allowed_types}
    started = clock()
    for _hop in range(max_redirects + 1):
        ip, url = _checked(url, resolver)
        remaining = deadline - (clock() - started)
        if remaining <= 0:
            raise FetchError("timeout")
        try:
            response = send(url, ip, min(CONNECT_TIMEOUT, remaining))
        except TimeoutError:
            raise FetchError("timeout") from None
        except OSError:
            raise FetchError("network") from None
        try:
            if response.status in _REDIRECTS:
                target = response.headers.get("location", "").strip()
                if not target:
                    raise FetchError("redirects")
                url = urljoin(url, target)
                continue
            return _read(
                response,
                url,
                max_bytes=max_bytes,
                wanted=wanted,
                deadline=deadline,
                started=started,
                clock=clock,
            )
        finally:
            response.close()
    raise FetchError("redirects")


def _read(  # noqa: PLR0913
    response: Response,
    url: str,
    *,
    max_bytes: int,
    wanted: set[str],
    deadline: float,
    started: float,
    clock: Callable[[], float],
) -> Fetched:
    if response.status != 200:  # noqa: PLR2004
        raise FetchError("status", str(response.status))
    content_type = (
        response.headers.get("content-type", "").split(";")[0].strip().lower()
    )
    if content_type not in wanted:
        raise FetchError("type", content_type or "yok")
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise FetchError("size")
    data = bytearray()
    try:
        for chunk in response.chunks():
            if clock() - started > deadline:
                raise FetchError("timeout")
            data += chunk
            if len(data) > max_bytes:
                raise FetchError("size")
    except TimeoutError:
        raise FetchError("timeout") from None
    except OSError:
        raise FetchError("network") from None
    return Fetched(bytes(data), content_type, url)
