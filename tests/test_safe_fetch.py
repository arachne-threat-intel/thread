import logging
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from unittest import mock

import requests

from threadcomponents.helpers import safe_fetch
from threadcomponents.helpers.safe_fetch import DisallowedURLError, check_url, is_public_address, safe_request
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

    def do_GET(self):
        _Handler.hits.append(self.path)
        status, headers, body = _Handler.routes.get(self.path, (404, {}, b"not found"))
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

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
            "not-an-ip",
        ]:
            with self.subTest(address=address):
                self.assertFalse(is_public_address(address))

    def test_allows_public_addresses(self):
        for address in [PUBLIC_IP, "1.1.1.1", "2606:4700:4700::1111"]:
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

    def test_no_connection_attempted_for_refused_url(self):
        with mock.patch.object(safe_fetch.socket, "socket") as new_socket, self.assertRaises(DisallowedURLError):
            safe_request("GET", "http://169.254.169.254/latest/meta-data/")
        new_socket.assert_not_called()

    def test_redirect_to_internal_address_is_refused(self):
        # An external page that redirects inwards: only the first hop is requested.
        redirect = mock.Mock(status_code=302, headers={"Location": "http://169.254.169.254/latest/"})
        resolver = fake_getaddrinfo({"news.example.test": [PUBLIC_IP]})
        with (
            mock.patch("socket.getaddrinfo", side_effect=resolver),
            mock.patch.object(requests.Session, "request", return_value=redirect) as session_request,
            self.assertRaises(DisallowedURLError),
        ):
            safe_request("GET", "http://news.example.test/article")
        self.assertEqual(session_request.call_count, 1)

    def test_dns_answer_changing_after_check_is_refused_at_connect(self):
        # First lookup (the pre-check) is public; the lookup at connect time is internal.
        answers = iter([[PUBLIC_IP], ["127.0.0.1"]])

        def resolver(host, port, *args, **kwargs):
            return fake_getaddrinfo({host: next(answers)})(host, port)

        with (
            mock.patch("socket.getaddrinfo", side_effect=resolver),
            self.assertRaises((DisallowedURLError, requests.exceptions.ConnectionError)) as caught,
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
        with self.assertRaises(requests.exceptions.RequestException):
            safe_request("GET", self.url("/big"), max_bytes=1024)

    def test_head_request(self):
        _Handler.routes = {"/page": (200, {}, b"")}
        response = safe_request("HEAD", self.url("/page"))
        self.assertEqual(response.status_code, 200)


class TestWebServiceUsesPolicy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.web_svc = WebService()

    async def test_verify_url_refuses_internal_url_before_url_allowed(self):
        with mock.patch.object(WebService, "url_allowed", new=mock.AsyncMock()) as url_allowed:
            for url in ["http://localhost/", "http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/"]:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    await self.web_svc.verify_url(None, url=url)
        url_allowed.assert_not_called()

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


if __name__ == "__main__":
    unittest.main()
