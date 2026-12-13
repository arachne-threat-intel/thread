"""Outbound request policy for fetching user-supplied URLs.

Every server-side fetch of a URL that a user supplied should go through ``safe_request``. It enforces:

- only ``http`` and ``https`` schemes;
- only public destinations: a host whose addresses include loopback, private, link-local, shared (carrier-grade
  NAT), multicast, reserved, unspecified or other non-global ranges is refused, including IPv4 addresses written
  inside IPv6 (IPv4-mapped, 6to4 and similar forms);
- a destination check before any connection is made, and again at connect time against the exact address used,
  so a DNS answer that changes between the check and the connection cannot reach a refused address;
- a fresh check on every redirect, with a hop limit;
- connect/read timeouts and a response size limit.

Environment proxy settings are ignored, because a proxy would make the connect-time check see the proxy's address
rather than the destination's.
"""

import ipaddress
import logging
import socket
import time
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import HTTPError, ReadTimeoutError

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = frozenset({"http", "https"})
DEFAULT_TIMEOUT = (5, 15)  # (connect, read) seconds
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_READ_SECONDS = 30
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# IPv6 ranges that carry an IPv4 address in their last 32 bits. Python's ipaddress treats some of them as global,
# so the embedded IPv4 address is checked as well: NAT64 (RFC 6052 and RFC 8215) and the deprecated
# IPv4-compatible form (::a.b.c.d).
_IPV4_EMBEDDING_NETWORKS = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("::/96"),
)
# Ranges refused explicitly, in addition to ipaddress's own checks. Site-local (fec0::/10) is deprecated and not
# globally routable; older Python releases also had incomplete range tables (CVE-2024-4032).
_REFUSED_NETWORKS = (ipaddress.ip_network("fec0::/10"),)


class DisallowedURLError(ValueError):
    """Raised when a URL or one of its redirects points somewhere the policy does not allow."""


class ResponseTooLarge(requests.exceptions.RequestException):
    """Raised when a response body is larger than the allowed size."""


def _embedded_ipv4(address):
    """Return an IPv4 address carried inside an IPv6 address (mapped, 6to4, Teredo, NAT64 or IPv4-compatible)."""
    if address.version != 6:
        return None
    if address.ipv4_mapped:
        return address.ipv4_mapped
    if address.sixtofour:
        return address.sixtofour
    if address.teredo:
        return address.teredo[1]
    if any(address in network for network in _IPV4_EMBEDDING_NETWORKS):
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def is_public_address(address):
    """Return True only if an IP address (string or ipaddress object) is a globally routable unicast address."""
    try:
        address = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if any(address.version == network.version and address in network for network in _REFUSED_NETWORKS):
        return False
    embedded = _embedded_ipv4(address)
    if embedded is not None and not is_public_address(embedded):
        return False
    # is_global excludes private, loopback, link-local, shared (100.64.0.0/10), reserved and unspecified ranges.
    return address.is_global and not address.is_multicast


def resolve_public_addresses(host, port):
    """Resolve a host and return its addresses, refusing the host if any address is not public.

    Refusing the whole host (rather than picking a public address) avoids hosts that mix public and internal
    answers being used to reach internal services.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise DisallowedURLError("The URL's host could not be resolved.") from error
    addresses = []
    for family, _, _, _, sockaddr in infos:
        address = sockaddr[0]
        if not is_public_address(address):
            raise DisallowedURLError("The URL does not point to a public website.")
        if (family, address) not in addresses:
            addresses.append((family, address))
    if not addresses:
        raise DisallowedURLError("The URL's host could not be resolved.")
    return addresses


def check_url(url):
    """Check a URL against the policy without connecting to it. Returns the parsed URL."""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except (TypeError, ValueError) as error:
        raise DisallowedURLError("The URL could not be parsed.") from error
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise DisallowedURLError("Only http and https URLs are allowed.")
    if not parsed.hostname:
        raise DisallowedURLError("The URL has no host.")
    if parsed.username or parsed.password:
        raise DisallowedURLError("URLs with credentials are not allowed.")
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    resolve_public_addresses(parsed.hostname, port or default_port)
    return parsed


def _connect_to_checked_address(conn):
    """Open a socket for a urllib3 connection, but only to an address that passes the policy."""
    addresses = resolve_public_addresses(conn._dns_host, conn.port)
    last_error = None
    for family, address in addresses:
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            for option in conn.socket_options or []:
                sock.setsockopt(*option)
            # urllib3 passes a number of seconds, None (blocking) or a "use the default" sentinel.
            if isinstance(conn.timeout, (int, float)):
                sock.settimeout(conn.timeout)
            if conn.source_address:
                sock.bind(conn.source_address)
            sock.connect((address, conn.port))
            return sock
        except OSError as error:
            last_error = error
            sock.close()
    raise last_error or OSError("Could not connect to the URL's host.")


class _CheckedHTTPConnection(HTTPConnection):
    def _new_conn(self):
        return _connect_to_checked_address(self)


class _CheckedHTTPSConnection(HTTPSConnection):
    def _new_conn(self):
        return _connect_to_checked_address(self)


class _CheckedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _CheckedHTTPConnection


class _CheckedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _CheckedHTTPSConnection


class _CheckedAdapter(HTTPAdapter):
    """Transport adapter whose connections only open sockets to addresses that pass the policy."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": _CheckedHTTPConnectionPool,
            "https": _CheckedHTTPSConnectionPool,
        }


def _new_session():
    session = requests.Session()
    session.trust_env = False  # Ignore proxy environment variables; see the module docstring.
    adapter = _CheckedAdapter(max_retries=0)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def _host_for_log(url):
    """Return only the host of a URL for logging, so paths or query strings carrying secrets are not logged."""
    try:
        return urlparse(url).hostname or "(no host)"
    except ValueError:
        return "(unparseable)"


def safe_request(
    method,
    url,
    timeout=DEFAULT_TIMEOUT,
    max_redirects=DEFAULT_MAX_REDIRECTS,
    max_bytes=DEFAULT_MAX_BYTES,
    headers=None,
    verify=True,
    max_read_seconds=DEFAULT_MAX_READ_SECONDS,
):
    """Make a GET or HEAD request to a user-supplied URL under the outbound request policy.

    Redirects are followed manually so each hop is checked. Returns a closed ``requests.Response`` whose ``url`` is
    the final URL. For GET, its content has been read in full, up to ``max_bytes``. For HEAD, its content is empty.
    Raises ``DisallowedURLError`` if the URL or any redirect breaks the policy, and
    ``requests.exceptions.RequestException`` for network errors, ``ResponseTooLarge`` for oversized bodies and
    ``requests.exceptions.Timeout`` when reading the body takes longer than ``max_read_seconds`` in total.
    ``verify`` is passed to requests for TLS certificate verification; leave it as True outside tests.
    """
    method = method.upper()
    if method not in {"GET", "HEAD"}:
        raise ValueError("safe_request only supports GET and HEAD.")

    current_url = url
    with _new_session() as session:
        adapter = session.get_adapter("https://")
        for hop in range(max_redirects + 1):
            try:
                check_url(current_url)
            except DisallowedURLError:
                logger.warning("Refused outbound request to host %s (hop %d)", _host_for_log(current_url), hop)
                raise
            prepared = session.prepare_request(requests.Request(method, current_url, headers=headers))
            # Send one hop on the adapter directly. Session.send() would run requests' redirect handling, which reads
            # the whole body of a redirect response, with no size limit, even when redirects aren't followed.
            response = adapter.send(prepared, stream=True, timeout=timeout, verify=verify)
            location = response.headers.get("Location")
            if response.status_code in _REDIRECT_STATUSES and location:
                # Discard the redirect body without reading it.
                response.close()
                current_url = urljoin(current_url, location)
                continue
            if method == "HEAD":
                # A HEAD response has no body. Its Content-Length describes the GET representation, so the size limit
                # doesn't apply.
                response._content = b""
                response._content_consumed = True
                response.close()
                return response
            with response:
                try:
                    return _read_limited(response, max_bytes, max_read_seconds)
                except ReadTimeoutError as error:
                    raise requests.exceptions.ReadTimeout("Reading the response timed out.") from error
                except HTTPError as error:
                    raise requests.exceptions.ConnectionError("Reading the response failed.") from error

    raise requests.exceptions.TooManyRedirects(f"Exceeded {max_redirects} redirects.")


def _read_limited(response, max_bytes, max_read_seconds=DEFAULT_MAX_READ_SECONDS):
    """Read a streamed response body, refusing bodies larger than ``max_bytes`` or slower than ``max_read_seconds``.

    The per-read timeout alone doesn't stop a server that sends a byte just often enough, so there is also an overall
    deadline.
    """
    try:
        declared = int(response.headers.get("Content-Length", "0"))
    except ValueError:
        declared = 0
    if declared > max_bytes:
        raise ResponseTooLarge("The response is larger than the allowed size.")
    deadline = time.monotonic() + max_read_seconds
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise requests.exceptions.Timeout("Reading the response took too long.")
        # read1() returns as soon as some data is available, so the deadline is checked between small reads even
        # when the server sends a Content-Length body slowly. Each read is still bounded by the read timeout.
        chunk = response.raw.read1(64 * 1024, decode_content=True)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLarge("The response is larger than the allowed size.")
        chunks.append(chunk)
    response._content = b"".join(chunks)
    response._content_consumed = True
    return response
