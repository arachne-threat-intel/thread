import asyncio
import ipaddress
import logging
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from unittest import mock

import requests
from urllib3.exceptions import ProtocolError

from threadcomponents.helpers import safe_fetch
from threadcomponents.helpers.safe_fetch import (
    DisallowedURLError,
    OutboundPolicy,
    ResponseTooLarge,
    check_url,
    is_public_address,
    safe_request,
)
from threadcomponents.service.web_svc import WebService

PUBLIC_IP = "93.184.216.34"


def fake_getaddrinfo(mapping):
    """Return a getaddrinfo replacement that resolves hostnames from ``mapping`` (host -> list of IPs)."""

    def _resolve(host, port, *args, **kwargs):
        if host not in mapping:
            raise socket.gaierror("unknown host")
        results = []
        for ip in mapping[host]:
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
            results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
        return results

    return _resolve


class _Handler(BaseHTTPRequestHandler):
    """Local test server. Records every request it receives."""

    routes: ClassVar[dict] = {}
    hits: ClassVar[list] = []

    bytes_sent = 0

    def _respond(self, send_body):
        _Handler.hits.append(self.path)
        status, headers, body = _Handler.routes.get(self.path, (404, {}, b"not found"))
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if body == "drip":
            # A Content-Length body sent one byte at a time, slowly
            self.send_header("Content-Length", "100")
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b"a")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
            return
        if isinstance(body, list):
            # Raw bytes written in order, then the last item one byte at a time, slowly
            self.end_headers()
            self.close_connection = True
            try:
                for part in body[:-1]:
                    self.wfile.write(part)
                for value in body[-1]:
                    self.wfile.write(bytes([value]))
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            return
        if body == "endless":
            # Sends until the client closes the connection, or 64 MB as a safety limit for the test
            self.end_headers()
            chunk = b"a" * 65536
            try:
                while send_body and _Handler.bytes_sent < 64 * 1024 * 1024:
                    self.wfile.write(chunk)
                    _Handler.bytes_sent += len(chunk)
            except OSError:
                pass
            self.close_connection = True
            return
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def do_GET(self):
        self._respond(send_body=True)

    def do_HEAD(self):
        self._respond(send_body=False)

    def log_message(self, *args):
        pass


class LocalServerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.routes = {}
        _Handler.hits = []
        _Handler.bytes_sent = 0


class TestPublicAddress(unittest.TestCase):
    def test_refuses_non_public_ranges(self):
        for address in [
            "127.0.0.1",
            "10.1.2.3",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "0.0.0.0",
            "224.0.0.1",
            "240.0.0.1",
            "255.255.255.255",
            "::1",
            "::",
            "fe80::1",
            "fc00::1",
            "ff02::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "2002:7f00:1::",
            "64:ff9b::7f00:1",
            "64:ff9b::a9fe:a9fe",
            "64:ff9b::a00:1",
            "64:ff9b:1::a9fe:a9fe",
            "::127.0.0.1",
            "::a9fe:a9fe",
            "::ffff:0:7f00:1",  # 127.0.0.1, RFC 2765 form
            "::ffff:0:a9fe:a9fe",  # 169.254.169.254
            "fec0::1",
            "not-an-ip",
        ]:
            with self.subTest(address=address):
                self.assertFalse(is_public_address(address))

    def test_allows_public_addresses(self):
        for address in [PUBLIC_IP, "1.1.1.1", "2606:4700:4700::1111", "64:ff9b::808:808"]:
            with self.subTest(address=address):
                self.assertTrue(is_public_address(address))


class TestCheckUrl(unittest.TestCase):
    def test_refuses_urls_from_acceptance_criteria(self):
        resolver = fake_getaddrinfo(
            {
                "localhost": ["127.0.0.1", "::1"],
                "127.0.0.1": ["127.0.0.1"],
                "::1": ["::1"],
                "169.254.169.254": ["169.254.169.254"],
                "internal.example.test": ["10.0.0.5"],
                "mixed.example.test": [PUBLIC_IP, "192.168.0.10"],
            }
        )
        with mock.patch("socket.getaddrinfo", side_effect=resolver):
            for url in [
                "http://localhost/",
                "http://127.0.0.1/",
                "http://[::1]/",
                "http://169.254.169.254/latest/meta-data/",
                "http://internal.example.test/",
                "http://mixed.example.test/",
            ]:
                with self.subTest(url=url), self.assertRaises(DisallowedURLError):
                    check_url(url)

    def test_refuses_other_schemes_and_credentials(self):
        resolver = fake_getaddrinfo({"news.example.test": [PUBLIC_IP]})
        with mock.patch("socket.getaddrinfo", side_effect=resolver):
            for url in [
                "file:///etc/passwd",
                "ftp://news.example.test/",
                "gopher://news.example.test/",
                "http://user:pass@news.example.test/",
                "http:///no-host",
                "http://news.example.test:notaport/",
            ]:
                with self.subTest(url=url), self.assertRaises(DisallowedURLError):
                    check_url(url)

    def test_refuses_unresolvable_host(self):
        with (
            mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo({})),
            self.assertRaises(DisallowedURLError),
        ):
            check_url("http://nowhere.example.test/")

    def test_refuses_hosts_that_are_not_valid_dns_names(self):
        for host in ["a..b", ".example.test", "a" * 64 + ".example.test"]:
            with self.subTest(host=host), self.assertRaises(DisallowedURLError):
                check_url(f"http://{host}/")

    def test_allows_public_url(self):
        resolver = fake_getaddrinfo({"news.example.test": [PUBLIC_IP]})
        with mock.patch("socket.getaddrinfo", side_effect=resolver):
            self.assertEqual(check_url("https://news.example.test/a").hostname, "news.example.test")


class TestSafeRequestRefusals(LocalServerTestCase):
    def test_local_server_is_never_contacted(self):
        _Handler.routes = {"/": (200, {}, b"secret")}
        for url in [f"http://127.0.0.1:{self.port}/", f"http://localhost:{self.port}/"]:
            with self.subTest(url=url), self.assertRaises(DisallowedURLError):
                safe_request("GET", url)
        self.assertEqual(_Handler.hits, [])

    def test_redirect_to_internal_address_is_refused(self):
        # An external page that redirects inwards: only the first hop is requested.
        redirect = mock.Mock(status_code=302, headers={"Location": "http://169.254.169.254/latest/"})
        resolver = fake_getaddrinfo({"news.example.test": [PUBLIC_IP]})
        with (
            mock.patch("socket.getaddrinfo", side_effect=resolver),
            mock.patch.object(safe_fetch._CheckedAdapter, "send", return_value=redirect) as adapter_send,
            self.assertRaises(DisallowedURLError),
        ):
            safe_request("GET", "http://news.example.test/article")
        self.assertEqual(adapter_send.call_count, 1)

    def test_dns_answer_changing_after_check_is_refused_at_connect(self):
        # First lookup (the pre-check) is public; the lookup at connect time is internal.
        answers = iter([[PUBLIC_IP], ["127.0.0.1"]])

        def resolver(host, port, *args, **kwargs):
            return fake_getaddrinfo({host: next(answers)})(host, port)

        with (
            mock.patch("socket.getaddrinfo", side_effect=resolver),
            self.assertRaises(DisallowedURLError) as caught,
        ):
            safe_request("GET", f"http://rebind.example.test:{self.port}/")
        self.assertIn("public", str(caught.exception))
        self.assertEqual(_Handler.hits, [])

    def test_refused_request_logs_host_only(self):
        url = "http://169.254.169.254/latest/meta-data/iam?token=abc123"
        with self.assertLogs(safe_fetch.logger, level=logging.WARNING) as logs, self.assertRaises(DisallowedURLError):
            safe_request("GET", url)
        output = "\n".join(logs.output)
        self.assertIn("169.254.169.254", output)
        self.assertNotIn("abc123", output)
        self.assertNotIn("meta-data", output)

    def test_only_get_and_head(self):
        with self.assertRaises(ValueError):
            safe_request("POST", "http://news.example.test/")


class TestSafeRequestFetching(LocalServerTestCase):
    """Fetch behaviour, using the local server with the public-address check relaxed for these tests only."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(safe_fetch, "is_public_address", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def test_follows_redirects_and_returns_final_url(self):
        _Handler.routes = {
            "/start": (301, {"Location": "/middle"}, b""),
            "/middle": (302, {"Location": self.url("/end")}, b""),
            "/end": (200, {"Content-Type": "text/html; charset=utf-8"}, b"<p>article</p>"),
        }
        response = safe_request("GET", self.url("/start"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.url, self.url("/end"))
        self.assertEqual(response.text, "<p>article</p>")
        self.assertEqual(_Handler.hits, ["/start", "/middle", "/end"])

    def test_redirect_limit(self):
        _Handler.routes = {"/loop": (302, {"Location": "/loop"}, b"")}
        with self.assertRaises(requests.exceptions.TooManyRedirects):
            safe_request("GET", self.url("/loop"), max_redirects=3)
        self.assertEqual(len(_Handler.hits), 4)

    def test_size_limit(self):
        _Handler.routes = {"/big": (200, {}, b"x" * 2048)}
        with self.assertRaises(ResponseTooLarge):
            safe_request("GET", self.url("/big"), max_bytes=1024)

    def test_size_limit_without_content_length(self):
        _Handler.routes = {"/stream": (200, {}, "endless")}
        with self.assertRaises(ResponseTooLarge):
            safe_request("GET", self.url("/stream"), max_bytes=1024 * 1024)

    def test_overall_read_deadline_for_slow_content_length_body(self):
        # Each byte arrives well within the read timeout, but the whole body would take 20 s.
        _Handler.routes = {"/drip": (200, {}, "drip")}
        started = time.monotonic()
        with self.assertRaises(requests.exceptions.Timeout):
            safe_request("GET", self.url("/drip"), max_read_seconds=0.5)
        self.assertLess(time.monotonic() - started, 2)

    def assert_read_deadline_applies(self, headers, body):
        _Handler.routes = {"/slow": (200, headers, body)}
        started = time.monotonic()
        with self.assertRaises(requests.exceptions.Timeout):
            safe_request("GET", self.url("/slow"), max_read_seconds=0.5)
        self.assertLess(time.monotonic() - started, 2)

    # In the next three tests the server keeps sending, but one read call waits for many socket reads.
    def test_overall_read_deadline_for_compressed_data_that_decodes_to_nothing(self):
        gzip_header_before_file_name = b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\x03"
        headers = {"Content-Encoding": "gzip", "Content-Length": "9999"}
        self.assert_read_deadline_applies(headers, [gzip_header_before_file_name, b"a" * 50])

    def test_overall_read_deadline_for_slow_chunk_size_line(self):
        self.assert_read_deadline_applies({"Transfer-Encoding": "chunked"}, [b"5;", b"a" * 50])

    def test_overall_read_deadline_for_slow_response_headers(self):
        # Without the blank line that end_headers() adds, the slow bytes are part of the headers
        with mock.patch.object(_Handler, "end_headers", _Handler.flush_headers):
            self.assert_read_deadline_applies({}, [b"X-Slow: ", b"a" * 50])

    def test_redirect_with_a_utf8_location(self):
        # send_header() writes Latin-1, so this puts the UTF-8 bytes of /caf\u00e9 on the wire
        location = "/caf\u00e9".encode().decode("latin-1")
        _Handler.routes = {
            "/start": (302, {"Location": location}, b""),
            "/caf%C3%A9": (200, {}, b"menu"),
        }
        self.assertEqual(safe_request("GET", self.url("/start")).content, b"menu")

    def test_malformed_redirect_is_refused(self):
        for location in ["http://[broken/", "/caf\u00e9"]:  # the second is Latin-1 on the wire, not UTF-8
            _Handler.routes = {"/start": (302, {"Location": location}, b"")}
            with self.subTest(location=location), self.assertRaises(DisallowedURLError):
                safe_request("GET", self.url("/start"))

    def test_interrupted_read_closes_response_and_raises_connection_error(self):
        response = requests.Response()
        response.status_code = 200
        response.raw = mock.Mock()
        response.raw.read1.side_effect = ProtocolError("Interrupted read")
        with (
            mock.patch.object(safe_fetch._CheckedAdapter, "send", return_value=response),
            self.assertRaises(requests.exceptions.ConnectionError),
        ):
            safe_request("GET", self.url("/article"))
        response.raw.close.assert_called_once_with()

    def test_head_request(self):
        _Handler.routes = {"/page": (200, {}, b"")}
        response = safe_request("HEAD", self.url("/page"))
        self.assertEqual(response.status_code, 200)

    def test_head_with_large_declared_size_succeeds(self):
        # A HEAD response's Content-Length describes the GET body, which isn't sent; the size cap doesn't apply.
        _Handler.routes = {"/large": (200, {"Content-Length": str(50 * 1024 * 1024)}, b"")}
        response = safe_request("HEAD", self.url("/large"), max_bytes=1024)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")

    def test_redirect_body_is_not_read(self):
        _Handler.routes = {
            "/start": (302, {"Location": "/end"}, "endless"),
            "/end": (200, {}, b"done"),
        }
        response = safe_request("GET", self.url("/start"), max_bytes=1024)
        self.assertEqual(response.text, "done")
        # Only what socket buffers hold before the client closes the connection, not the whole 64 MB.
        self.assertLess(_Handler.bytes_sent, 16 * 1024 * 1024)


class TestWebServiceUsesPolicy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.web_svc = WebService()

    async def test_verify_url_refuses_internal_url_before_url_allowed(self):
        with mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()) as url_allowed:
            for url in ["http://localhost/", "http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/"]:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    await self.web_svc.verify_url(None, url=url)
        url_allowed.assert_not_called()

    async def test_verify_url_refuses_ip_literal_before_any_request(self):
        with (
            mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()) as url_allowed,
            mock.patch.object(WebService, "get_response_from_url") as fetch,
            mock.patch.object(safe_fetch, "is_public_address", return_value=True),
            self.assertRaises(ValueError),
        ):
            await self.web_svc.verify_url(None, url=f"http://{PUBLIC_IP}/")
        url_allowed.assert_not_called()
        fetch.assert_not_called()

    async def test_verify_url_reports_body_failures_as_validation_errors(self):
        for error in (ResponseTooLarge, requests.exceptions.ReadTimeout):
            with (
                self.subTest(error=error),
                mock.patch("threadcomponents.service.web_svc.check_url"),
                mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()),
                mock.patch.object(WebService, "get_response_from_url", side_effect=error),
                self.assertRaises(ValueError),
            ):
                await self.web_svc.verify_url(None, url="https://news.example.test/")

    def test_get_response_from_url_refuses_internal_url(self):
        self.assertIsNone(self.web_svc.get_response_from_url("http://169.254.169.254/", log_errors=False))
        with self.assertRaises(DisallowedURLError):
            self.web_svc.get_response_from_url("http://169.254.169.254/", log_errors=False, allow_error=False)

    async def test_map_all_html_does_not_fetch_refused_url(self):
        with mock.patch("newspaper.Article.download") as download:
            result = await self.web_svc.map_all_html("http://169.254.169.254/")
        self.assertEqual(result, (None, None))
        download.assert_not_called()

    def test_urls_match_with_refused_url(self):
        with self.assertRaises(ValueError):
            self.web_svc.urls_match(testing_url="http://127.0.0.1/a", matches_with="http://127.0.0.1/b")


def _make_certificates(directory, hostname):
    """Create a test CA and a server certificate for ``hostname`` with openssl. Returns (ca_path, cert_path, key_path)."""

    def path(name):
        return os.path.join(directory, name)

    ec_key = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]
    with open(path("ca.cnf"), "w") as f:
        f.write(
            "[req]\ndistinguished_name=dn\n[dn]\n[ca]\nbasicConstraints=critical,CA:TRUE\n"
            "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n"
        )
    with open(path("server.cnf"), "w") as f:
        f.write(
            f"subjectAltName=DNS:{hostname}\nbasicConstraints=critical,CA:FALSE\n"
            "extendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature\n"
            "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
        )
    commands = [
        ["openssl", "req", "-x509", *ec_key, "-keyout", path("ca.key"), "-out", path("ca.pem"), "-days", "1"]
        + ["-subj", "/CN=Thread test CA", "-config", path("ca.cnf"), "-extensions", "ca"],
        ["openssl", "req", *ec_key, "-keyout", path("key.pem"), "-out", path("server.csr"), "-subj", f"/CN={hostname}"]
        + ["-config", path("ca.cnf")],
        ["openssl", "x509", "-req", "-in", path("server.csr"), "-CA", path("ca.pem"), "-CAkey", path("ca.key")]
        + ["-CAcreateserial", "-out", path("cert.pem"), "-days", "1", "-extfile", path("server.cnf")],
    ]
    for command in commands:
        subprocess.run(command, check=True, capture_output=True)
    return path("ca.pem"), path("cert.pem"), path("key.pem")


class TestOutboundPolicy(unittest.TestCase):
    """The opt-in allowlist for internal or airgapped networks."""

    def test_default_policy_allows_public_only(self):
        policy = OutboundPolicy()
        self.assertTrue(policy.allows(PUBLIC_IP))
        for address in ["10.20.1.5", "192.168.5.10", "172.16.0.1", "fd12:3456::1"]:
            with self.subTest(address=address):
                self.assertFalse(policy.allows(address))

    def test_listed_range_is_allowed_and_others_are_not(self):
        policy = OutboundPolicy(allowed_networks=["10.20.0.0/16", "fd12:3456::/32"])
        for address in ["10.20.1.5", "10.20.255.254", "fd12:3456::1", PUBLIC_IP]:
            with self.subTest(address=address):
                self.assertTrue(policy.allows(address))
        for address in ["10.21.0.1", "192.168.5.10", "fd99::1"]:
            with self.subTest(address=address):
                self.assertFalse(policy.allows(address))

    def test_never_allowed_addresses_stay_refused_inside_wide_ranges(self):
        policy = OutboundPolicy(allowed_networks=["10.0.0.0/8", "fc00::/7"])
        # Startup refuses ranges this wide; set them directly to check the per-address refusals.
        policy.allowed_networks += (ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0"))
        for address in [
            "127.0.0.1",
            "169.254.169.254",  # cloud metadata
            "fd00:ec2::254",  # AWS IPv6 metadata
            "::1",
            "fe80::1",
            "0.0.0.0",
            "224.0.0.1",
            "::ffff:127.0.0.1",  # loopback written inside IPv6
            "::ffff:169.254.169.254",
            "64:ff9b::a9fe:a9fe",  # NAT64 form of the metadata address
            "0.1.2.3",
            "240.0.0.1",
            "255.255.255.255",
            "100.100.100.200",  # Alibaba Cloud metadata
        ]:
            with self.subTest(address=address):
                self.assertFalse(policy.allows(address))
        self.assertTrue(policy.allows("10.20.1.5"))

    def test_overly_wide_ranges_are_rejected(self):
        for value in [["0.0.0.0/0"], ["10.0.0.0/7"], ["::/0"], ["fc00::/6"]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                OutboundPolicy(allowed_networks=value)
        OutboundPolicy(allowed_networks=["10.0.0.0/8", "fc00::/7"])

    def test_embedded_ipv4_must_also_be_allowed(self):
        policy = OutboundPolicy(allowed_networks=["::ffff:0:0/96"])
        self.assertFalse(policy.allows("::ffff:10.20.1.5"))
        policy = OutboundPolicy(allowed_networks=["::ffff:0:0/96", "10.20.0.0/16"])
        self.assertTrue(policy.allows("::ffff:10.20.1.5"))

    def test_bad_configuration_is_rejected(self):
        for value in ["10.20.0.0/16", "not-a-range", ["10.20.0.0/33"], ["nonsense"], {"a": 1}]:
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                OutboundPolicy(allowed_networks=value)
        for value in [["127.0.0.0/8"], ["169.254.0.0/16"], ["fe80::/10"], ["224.0.0.0/4"], ["::1/128"]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                OutboundPolicy(allowed_networks=value)

    def test_check_url_uses_policy(self):
        policy = OutboundPolicy(allowed_networks=["10.20.0.0/16"])
        with mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo({"intranet.example": ["10.20.1.5"]})):
            with self.assertRaises(DisallowedURLError):
                check_url("http://intranet.example/report")
            check_url("http://intranet.example/report", policy=policy)

    def test_mixed_answers_still_refuse_the_host(self):
        policy = OutboundPolicy(allowed_networks=["10.20.0.0/16"])
        mapping = {"mixed.example": ["10.20.1.5", "169.254.169.254"]}
        with (
            mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo(mapping)),
            self.assertRaises(DisallowedURLError),
        ):
            check_url("http://mixed.example/", policy=policy)


class TestAllowlistedFetch(LocalServerTestCase):
    """A real fetch to an allowed internal address, and connect-time enforcement of the policy."""

    def url(self, host, path):
        return f"http://{host}:{self.port}{path}"

    def connect_local(self, conn, policy=None):
        """Check the policy for real, then connect to the local test server."""
        safe_fetch.resolve_public_addresses(conn._dns_host, conn.port, policy=policy)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect(("127.0.0.1", self.port))
        return sock

    def test_redirect_out_of_allowed_range_is_refused(self):
        # Loopback can't be allowlisted, so the local server stands in for an internal host via a resolver mapping.
        _Handler.routes = {"/start": (302, {"Location": "http://elsewhere.example/"}, b"")}
        policy = OutboundPolicy(allowed_networks=["10.20.0.0/16"])
        mapping = {"intranet.example": ["10.20.1.5"], "elsewhere.example": ["192.168.9.9"]}

        with (
            mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo(mapping)),
            mock.patch.object(safe_fetch, "_connect_to_checked_address", side_effect=self.connect_local),
            self.assertRaises(DisallowedURLError),
        ):
            safe_request("GET", self.url("intranet.example", "/start"), policy=policy)
        self.assertEqual(_Handler.hits, ["/start"])

    def test_allowed_internal_fetch_succeeds(self):
        _Handler.routes = {"/report": (200, {"Content-Type": "text/html"}, b"<p>internal</p>")}
        policy = OutboundPolicy(allowed_networks=["10.20.0.0/16"])

        with (
            mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo({"intranet.example": ["10.20.1.5"]})),
            mock.patch.object(safe_fetch, "_connect_to_checked_address", side_effect=self.connect_local),
        ):
            response = safe_request("GET", self.url("intranet.example", "/report"), policy=policy)
        self.assertEqual(response.text, "<p>internal</p>")

    def test_connect_time_check_uses_policy(self):
        policy = OutboundPolicy(allowed_networks=["10.20.0.0/16"])
        conn = mock.Mock(_dns_host="intranet.example", port=80)
        mapping = {"intranet.example": ["10.21.0.1"]}
        with (
            mock.patch("socket.getaddrinfo", side_effect=fake_getaddrinfo(mapping)),
            self.assertRaises(DisallowedURLError),
        ):
            safe_fetch._connect_to_checked_address(conn, policy=policy)


class TestWebServiceAllowlist(unittest.IsolatedAsyncioTestCase):
    async def test_default_web_service_is_strict(self):
        web_svc = WebService()
        self.assertEqual(web_svc.outbound_policy.allowed_networks, ())
        with mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()), self.assertRaises(ValueError):
            await web_svc.verify_url(None, url="http://10.20.1.5/")

    async def test_allowed_internal_ip_literals_are_accepted(self):
        for network, url in [
            ("10.20.0.0/16", "http://10.20.1.5/report"),
            ("fd12:3456::/32", "http://[fd12:3456::5]/report"),
        ]:
            web_svc = WebService(outbound_allowed_networks=[network])
            with (
                self.subTest(url=url),
                mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()),
                mock.patch.object(WebService, "get_response_from_url") as fetch,
            ):
                await web_svc.verify_url(None, url=url)
                fetch.assert_called_once()

    async def test_public_ip_literal_is_still_refused_with_allowlist(self):
        web_svc = WebService(outbound_allowed_networks=["10.20.0.0/16"])
        with mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()), self.assertRaises(ValueError):
            await web_svc.verify_url(None, url=f"http://{PUBLIC_IP}/")

    def test_get_response_from_url_passes_policy(self):
        web_svc = WebService(outbound_allowed_networks=["10.20.0.0/16"])
        with mock.patch("threadcomponents.service.web_svc.safe_request") as request:
            web_svc.get_response_from_url("http://intranet.example/")
        self.assertIs(request.call_args.kwargs["policy"], web_svc.outbound_policy)


class TestFetchedPageHandling(LocalServerTestCase):
    """What happens to a page once the policy has let it through."""

    def url(self, path):
        return f"http://news.example.test:{self.port}{path}"

    def resolve_to(self, *addresses):
        # Loopback can't be allowlisted, so stand in for name resolution to reach the local server
        return mock.patch.object(safe_fetch, "resolve_public_addresses", return_value=[*addresses])

    def test_map_all_html_keeps_non_ascii_text_when_no_charset_is_declared(self):
        sentence = "The actor\u2019s \u201cIndustroyer\u201d malware was used against the power grid in the country."
        page = f"<html><body><article><p>{sentence}</p><p>{sentence}</p></article></body></html>"
        _Handler.routes = {"/report": (200, {"Content-Type": "text/html"}, page.encode("utf-8"))}
        with self.resolve_to((socket.AF_INET, "127.0.0.1")):
            _, article = asyncio.run(WebService().map_all_html(self.url("/report")))
        self.assertIn(sentence, article.text)

    def test_stalled_body_raises_read_timeout(self):
        _Handler.routes = {"/slow": (200, {}, "drip")}
        with (
            self.resolve_to((socket.AF_INET, "127.0.0.1")),
            self.assertRaises(requests.exceptions.ReadTimeout),
        ):
            safe_request("GET", self.url("/slow"), timeout=(5, 0.1))

    def test_cookies_set_on_a_redirect_are_sent_to_the_same_host_only(self):
        headers = []
        original = _Handler.do_GET

        def record(handler):
            headers.append((handler.headers["Host"].split(":")[0], handler.headers.get("Cookie")))
            original(handler)

        _Handler.routes = {
            "/start": (302, {"Location": "/next", "Set-Cookie": "consent=yes"}, b""),
            "/next": (302, {"Location": f"http://other.example.org:{self.port}/end"}, b""),
            "/end": (200, {}, b"ok"),
        }
        with self.resolve_to((socket.AF_INET, "127.0.0.1")), mock.patch.object(_Handler, "do_GET", record):
            safe_request("GET", self.url("/start"))
        self.assertEqual(
            headers, [("news.example.test", None), ("news.example.test", "consent=yes"), ("other.example.org", None)]
        )

    def test_connect_falls_back_to_the_next_address(self):
        _Handler.routes = {"/page": (200, {}, b"ok")}
        # Nothing listens on 127.0.0.2, so the first connection attempt fails
        with self.resolve_to((socket.AF_INET, "127.0.0.2"), (socket.AF_INET, "127.0.0.1")):
            self.assertEqual(safe_request("GET", self.url("/page")).content, b"ok")


class TestRefusalReasons(unittest.IsolatedAsyncioTestCase):
    async def test_refused_url_says_why(self):
        for url, reason in [
            ("http://10.20.1.5/", "use an IP address"),
            ("http://localhost/", "does not point to a public website"),
        ]:
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, reason):
                await WebService().verify_url(None, url=url)


class TestWebServiceFetchDetails(unittest.TestCase):
    def test_fetches_identify_thread(self):
        with mock.patch("threadcomponents.service.web_svc.safe_request") as request:
            WebService().get_response_from_url("http://example.test/")
        self.assertTrue(request.call_args.kwargs["headers"]["User-Agent"].startswith("Thread/"))

    def test_urls_match_when_the_second_url_cannot_be_fetched(self):
        first = mock.Mock(url="https://example.test/report")
        with mock.patch.object(WebService, "get_response_from_url", side_effect=[first, None]):
            self.assertFalse(WebService().urls_match("https://example.test/report", "http://10.0.0.1/"))


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to create test certificates")
class TestHttpsHostnameChecks(unittest.TestCase):
    """The connect-time check changes only the address dialled: TLS must still use the URL's hostname."""

    HOSTNAME = "news.example.test"

    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.ca_path, cert_path, key_path = _make_certificates(cls.tempdir.name, cls.HOSTNAME)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        cls.sni_names = []

        def record_sni(ssl_socket, server_name, ssl_context):
            cls.sni_names.append(server_name)

        context.sni_callback = record_sni
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tempdir.cleanup()

    def setUp(self):
        _Handler.routes = {"/": (200, {}, b"secure page")}
        _Handler.hits = []
        type(self).sni_names.clear()
        # Both names resolve to the local test server; treat its address as public for this test only.
        resolver = fake_getaddrinfo({self.HOSTNAME: ["127.0.0.1"], "other.example.test": ["127.0.0.1"]})
        for patcher in (
            mock.patch("socket.getaddrinfo", side_effect=resolver),
            mock.patch.object(safe_fetch, "is_public_address", return_value=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sni_and_certificate_use_url_hostname(self):
        response = safe_request("GET", f"https://{self.HOSTNAME}:{self.port}/", verify=self.ca_path)
        self.assertEqual(response.text, "secure page")
        self.assertIn(self.HOSTNAME, self.sni_names)

    def test_overall_read_deadline_applies_over_tls(self):
        _Handler.routes = {"/": (200, {}, "drip")}
        started = time.monotonic()
        with self.assertRaises(requests.exceptions.Timeout):
            safe_request("GET", f"https://{self.HOSTNAME}:{self.port}/", verify=self.ca_path, max_read_seconds=0.5)
        self.assertLess(time.monotonic() - started, 2)

    def test_private_ca_bundle_from_the_environment_is_trusted(self):
        url = f"https://{self.HOSTNAME}:{self.port}/"
        for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: self.ca_path}, clear=True):
                self.assertEqual(safe_request("GET", url).text, "secure page")
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(requests.exceptions.SSLError):
            safe_request("GET", url)

    def test_certificate_for_another_host_is_rejected(self):
        with self.assertRaises(requests.exceptions.SSLError):
            safe_request("GET", f"https://other.example.test:{self.port}/", verify=self.ca_path)
        self.assertEqual(_Handler.hits, [])


if __name__ == "__main__":
    unittest.main()
