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

By default only public destinations are allowed. An operator running Thread on an internal or airgapped network can
list internal ranges to allow in ``OutboundPolicy(allowed_networks=...)`` (config key ``outbound-allowed-networks``).
Loopback, link-local and other cloud metadata endpoints, unspecified, multicast and reserved addresses are refused
even when a listed range covers them, and ranges wider than /8 (IPv4) or /7 (IPv6) are rejected.
"""

import io
import ipaddress
import logging
import os
import socket
import time
from functools import partial
from http.client import HTTPResponse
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
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated (RFC 2765)
)
# Ranges refused explicitly, in addition to ipaddress's own checks. Site-local (fec0::/10) is deprecated and not
# globally routable; older Python releases also had incomplete range tables (CVE-2024-4032).
_REFUSED_NETWORKS = (ipaddress.ip_network("fec0::/10"),)
# Ranges that an operator's allowlist can never open: cloud metadata services live here (169.254.169.254 and the
# AWS IPv6 endpoint fd00:ec2::254), and loopback reaches services on Thread's own host.
_NEVER_ALLOWED_NETWORKS = (
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IPv6 metadata
    ipaddress.ip_network("100.100.100.200/32"),  # Alibaba Cloud metadata
    ipaddress.ip_network("0.0.0.0/8"),  # "this network"
    ipaddress.ip_network("240.0.0.0/4"),  # reserved, including broadcast 255.255.255.255
)
# The widest ranges an operator may list. Wider ones would open most of the address space by mistake.
_MIN_PREFIX = {4: 8, 6: 7}
# A configured range that sits entirely inside one of these is a mistake, so it's rejected at startup.
_UNOPENABLE_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/32"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
    *_NEVER_ALLOWED_NETWORKS,
)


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
    address = _parse_address(address)
    if address is None:
        return False
    if any(address.version == network.version and address in network for network in _REFUSED_NETWORKS):
        return False
    embedded = _embedded_ipv4(address)
    if embedded is not None and not is_public_address(embedded):
        return False
    # is_global excludes private, loopback, link-local, shared (100.64.0.0/10), reserved and unspecified ranges.
    return address.is_global and not address.is_multicast


def _parse_address(address):
    try:
        return ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return None


def _never_allowed(address):
    """Return True for addresses that no operator allowlist can open."""
    if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast:
        return True
    if any(address.version == network.version and address in network for network in _NEVER_ALLOWED_NETWORKS):
        return True
    embedded = _embedded_ipv4(address)
    return embedded is not None and _never_allowed(embedded)


class OutboundPolicy:
    """Which destinations user-supplied URLs may reach.

    With no ``allowed_networks`` (the default), only public addresses are allowed. ``allowed_networks`` is a list of
    CIDR ranges, such as ``["10.20.0.0/16"]``, that are also allowed, for Thread running on an internal or airgapped
    network. A range that is entirely loopback, link-local, unspecified or multicast is rejected as a configuration
    error, and those addresses stay refused inside any wider range.
    """

    def __init__(self, allowed_networks=None):
        if allowed_networks is None:
            allowed_networks = []
        if isinstance(allowed_networks, (str, bytes)) or not isinstance(allowed_networks, (list, tuple)):
            raise TypeError("outbound-allowed-networks must be a list of CIDR ranges, for example ['10.20.0.0/16'].")
        networks = []
        for entry in allowed_networks:
            try:
                network = ipaddress.ip_network(str(entry).strip(), strict=False)
            except ValueError as error:
                raise ValueError(f"outbound-allowed-networks has an invalid range: {entry!r}") from error
            if network.prefixlen < _MIN_PREFIX[network.version]:
                raise ValueError(
                    f"outbound-allowed-networks range {entry!r} is too wide: list specific internal ranges, no wider "
                    "than /8 for IPv4 or /7 for IPv6."
                )
            if any(
                network.version == unopenable.version and network.subnet_of(unopenable)
                for unopenable in _UNOPENABLE_NETWORKS
            ):
                raise ValueError(
                    f"outbound-allowed-networks can't open {entry!r}: loopback, link-local, unspecified and "
                    "multicast addresses are always refused."
                )
            networks.append(network)
        self.allowed_networks = tuple(networks)

    def allows(self, address):
        """Return True if an IP address (string or ipaddress object) may be reached under this policy."""
        if is_public_address(address):
            return True
        if not self.allowed_networks:
            return False
        parsed = _parse_address(address)
        if parsed is None or _never_allowed(parsed):
            return False
        targets = [parsed]
        embedded = _embedded_ipv4(parsed)
        if embedded is not None:
            targets.append(embedded)
        return all(
            is_public_address(target)
            or any(target.version == network.version and target in network for network in self.allowed_networks)
            for target in targets
        )

    def allows_internal_literal(self, address):
        """Return True if an IP address typed directly in a URL falls inside an operator-allowed internal range.

        URLs written with a bare IP address are refused by default. On an internal network, an address inside an
        allowed range is accepted.
        """
        parsed = _parse_address(address)
        if parsed is None or not self.allowed_networks or not self.allows(parsed):
            return False
        return any(parsed.version == network.version and parsed in network for network in self.allowed_networks)


STRICT_POLICY = OutboundPolicy()


def resolve_public_addresses(host, port, policy=None):
    """Resolve a host and return its addresses, refusing the host if any address is not allowed.

    Only public addresses are allowed unless ``policy`` lists internal ranges. Refusing the whole host (rather than
    picking an allowed address) avoids hosts that mix allowed and internal answers being used to reach internal
    services.
    """
    policy = policy or STRICT_POLICY
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError) as error:  # ValueError: a host that isn't a valid DNS name, like "a..b"
        raise DisallowedURLError("The URL's host could not be resolved.") from error
    addresses = []
    for family, _, _, _, sockaddr in infos:
        address = sockaddr[0]
        if not policy.allows(address):
            raise DisallowedURLError("The URL does not point to a public website.")
        if (family, address) not in addresses:
            addresses.append((family, address))
    if not addresses:
        raise DisallowedURLError("The URL's host could not be resolved.")
    return addresses


def check_url(url, policy=None):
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
    resolve_public_addresses(parsed.hostname, port or default_port, policy=policy)
    return parsed


def _connect_to_checked_address(conn, policy=None):
    """Open a socket for a urllib3 connection, but only to an address that passes the policy."""
    addresses = resolve_public_addresses(conn._dns_host, conn.port, policy=policy)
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


class _DeadlineReader(io.RawIOBase):
    """Raw socket reader that refuses to start another read once a deadline has passed."""

    def __init__(self, raw, deadline):
        super().__init__()
        self._raw = raw
        self._deadline = deadline

    def readable(self):
        return True

    def fileno(self):
        return self._raw.fileno()

    def readinto(self, buffer):
        if time.monotonic() > self._deadline:
            raise TimeoutError("Reading the response took too long.")
        return self._raw.readinto(buffer)

    def close(self):
        self._raw.close()
        super().close()


class _DeadlineResponse(HTTPResponse):
    """HTTP response with one deadline for its headers and body.

    One read call on a response can wait for many socket reads (response headers, chunk sizes, compressed data that
    decodes to nothing yet), so the deadline is checked before every socket read.
    """

    def __init__(self, sock, *args, max_read_seconds, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(_DeadlineReader(self.fp.detach(), time.monotonic() + max_read_seconds))


def _pool_classes(policy, max_read_seconds):
    """Return urllib3 pool classes that only connect to addresses that pass ``policy``, with a read deadline."""
    response_factory = staticmethod(partial(_DeadlineResponse, max_read_seconds=max_read_seconds))

    class _CheckedHTTPConnection(HTTPConnection):
        response_class = response_factory

        def _new_conn(self):
            return _connect_to_checked_address(self, policy=policy)

    class _CheckedHTTPSConnection(HTTPSConnection):
        response_class = response_factory

        def _new_conn(self):
            return _connect_to_checked_address(self, policy=policy)

    class _CheckedHTTPConnectionPool(HTTPConnectionPool):
        ConnectionCls = _CheckedHTTPConnection

    class _CheckedHTTPSConnectionPool(HTTPSConnectionPool):
        ConnectionCls = _CheckedHTTPSConnection

    return {"http": _CheckedHTTPConnectionPool, "https": _CheckedHTTPSConnectionPool}


class _CheckedAdapter(HTTPAdapter):
    """Transport adapter that only connects to addresses that pass the policy, with a read deadline."""

    def __init__(self, *args, policy=None, max_read_seconds=DEFAULT_MAX_READ_SECONDS, **kwargs):
        # Set before super().__init__(), which calls init_poolmanager().
        self.policy = policy or STRICT_POLICY
        self.max_read_seconds = max_read_seconds
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = _pool_classes(self.policy, self.max_read_seconds)


def _new_session(policy=None, max_read_seconds=DEFAULT_MAX_READ_SECONDS):
    session = requests.Session()
    session.trust_env = False  # Ignore proxy environment variables; see the module docstring.
    adapter = _CheckedAdapter(max_retries=0, policy=policy, max_read_seconds=max_read_seconds)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def _redirect_url(current_url, location):
    """Return the absolute URL that a Location header points to."""
    try:
        # http.client decodes headers as Latin-1, but a non-ASCII Location is nearly always UTF-8. requests' own
        # redirect handling makes the same correction.
        return urljoin(current_url, location.encode("latin-1").decode("utf-8"))
    except ValueError as error:
        raise DisallowedURLError("The URL redirects to an address that could not be parsed.") from error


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
    policy=None,
):
    """Make a GET or HEAD request to a user-supplied URL under the outbound request policy.

    Redirects are followed manually so each hop is checked. Returns a closed ``requests.Response`` whose ``url`` is
    the final URL. For GET, its content has been read in full, up to ``max_bytes``. For HEAD, its content is empty.
    Raises ``DisallowedURLError`` if the URL or any redirect breaks the policy, and
    ``requests.exceptions.RequestException`` for network errors, ``ResponseTooLarge`` for oversized bodies and
    ``requests.exceptions.Timeout`` when reading one response (headers and body) takes longer than
    ``max_read_seconds`` in total. The deadline is checked before each socket read, so a read already waiting can
    overrun it by up to the read timeout.
    ``verify`` is passed to requests for TLS certificate verification; leave it as True outside tests.
    ``policy`` is an ``OutboundPolicy``; the default allows public destinations only.
    """
    method = method.upper()
    if method not in {"GET", "HEAD"}:
        raise ValueError("safe_request only supports GET and HEAD.")

    current_url = url
    policy = policy or STRICT_POLICY
    if verify is True:
        # Proxy settings are ignored, but a private CA bundle set in the environment should still apply
        verify = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or True
    with _new_session(policy, max_read_seconds) as session:
        adapter = session.get_adapter("https://")
        for hop in range(max_redirects + 1):
            try:
                check_url(current_url, policy=policy)
            except DisallowedURLError:
                logger.warning("Refused outbound request to host %s (hop %d)", _host_for_log(current_url), hop)
                raise
            prepared = session.prepare_request(requests.Request(method, current_url, headers=headers))
            # Send one hop on the adapter directly. Session.send() would run requests' redirect handling, which reads
            # the whole body of a redirect response, with no size limit, even when redirects aren't followed.
            response = adapter.send(prepared, stream=True, timeout=timeout, verify=verify)
            location = response.headers.get("Location")
            if response.status_code in _REDIRECT_STATUSES and location:
                # Keep cookies set by this hop, as requests' own redirect handling does
                requests.cookies.extract_cookies_to_jar(session.cookies, prepared, response.raw)
                # Discard the redirect body without reading it.
                response.close()
                current_url = _redirect_url(current_url, location)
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
    deadline. ``_DeadlineResponse`` applies it to socket reads; the check here also covers time spent decompressing.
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
        # read1() returns as soon as some data is available, so the size and time limits are checked often.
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
