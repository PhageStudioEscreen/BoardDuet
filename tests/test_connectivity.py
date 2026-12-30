import socket
import ssl
import threading
import unittest
from unittest.mock import MagicMock, call, patch
from urllib.error import HTTPError, URLError

from boardduet.connectivity import NetworkLatency, REGISTRY, measure, probe


class NetworkTests(unittest.TestCase):
    def test_anonymous_errors(self):
        with patch("boardduet.connectivity.urllib.request.build_opener") as factory:
            for reason, expected in [(socket.gaierror(), "dns"), (TimeoutError(), "timeout"),
                                     (ssl.SSLCertVerificationError(), "certificate"), (ssl.SSLError(), "tls"),
                                     (ConnectionError(), "offline")]:
                factory.return_value.open.side_effect = URLError(reason)
                self.assertEqual(probe("github.com"), expected)
            for status, expected in [(429, "limit"), (403, "denied"), (500, "http")]:
                factory.return_value.open.side_effect = HTTPError("", status, "", {}, None)
                self.assertEqual(probe("api.github.com"), expected)
            request = factory.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.github.com/")
            self.assertFalse(request.has_header("Authorization"))

    def test_parallel_and_throttled(self):
        barrier = threading.Barrier(2, timeout=2)

        def check(host, path):
            barrier.wait()
            return dict(status="ok", ms={("github.com", "/"): 42, REGISTRY: 105}[(host, path)])

        with patch("boardduet.connectivity.measure", side_effect=check) as call:
            network = NetworkLatency()
            for _ in range(2):
                self.assertEqual(network.check(), {"github": dict(status="ok", ms=42), "docker": dict(status="ok", ms=105)})
            self.assertEqual(call.call_count, 2)

    @staticmethod
    def response(status=200, headers=None):
        response = MagicMock(status=status, headers=headers or {})
        response.__enter__.return_value = response
        return response

    def test_warm_latency_excludes_connection_and_first_head(self):
        with patch("boardduet.connectivity._connection") as factory, \
                patch("boardduet.connectivity.time.perf_counter", side_effect=[10, 10.32, 10.59, 10.6, 10.801]):
            conn = factory.return_value
            conn.getresponse.side_effect = [self.response(), self.response()]
            self.assertEqual(measure("github.com", "/"), dict(status="ok", first_ms=590, ms=201))
            conn.connect.assert_called_once()
            self.assertEqual(conn.request.call_args_list, [call("HEAD", "/", headers={"User-Agent": "BoardDuet"})]*2)
            conn.close.assert_called_once()

    def test_registry_challenge_counts_as_reachable_only_for_docker(self):
        headers = {"WWW-Authenticate": 'Bearer realm="https://auth.docker.io/token",service="registry.docker.io"'}
        with patch("boardduet.connectivity._connection") as factory:
            for target, challenge, status in [(REGISTRY, headers, "ok"), (REGISTRY, {}, "denied"),
                                               (("github.com", "/"), headers, "denied")]:
                factory.return_value.getresponse.return_value = self.response(401, challenge)
                self.assertEqual(measure(*target)["status"], status)

    def test_timeout_does_not_fall_back_to_cold_measurement(self):
        with patch("boardduet.connectivity._connection") as factory:
            conn = factory.return_value
            conn.getresponse.side_effect = [self.response(), TimeoutError()]
            result = measure(*REGISTRY)
            self.assertIn("first_ms", result)
            self.assertEqual(result["status"], "timeout")
            self.assertNotIn("ms", result)
            conn.connect.side_effect = TimeoutError()
            self.assertEqual(measure(*REGISTRY), dict(status="timeout"))
            conn.close.assert_called()

    def test_busy_resolver_is_bounded_and_does_not_overwrite_retry(self):
        stalled = threading.Event()
        def delayed(host, path):
            if host == "github.com":
                stalled.wait(2)
            return dict(status="ok", ms=90)
        with patch("boardduet.connectivity.TIMEOUT", .15), patch("boardduet.connectivity.measure", side_effect=delayed):
            check = NetworkLatency()
            try:
                result = check.check()
                self.assertEqual(result["github"], dict(status="timeout"))
                self.assertEqual(result["docker"]["ms"], 90)
            finally:
                stalled.set()
                check.workers["github"].join(1)
            self.assertEqual(check.check()["github"], dict(status="timeout"))
            check.started -= 3
            self.assertEqual(check.check()["github"]["ms"], 90)

    def test_proxy_and_bypass(self):
        from boardduet.connectivity import _connection
        with patch("boardduet.connectivity.HTTPSConnection") as factory, \
                patch("urllib.request.getproxies", return_value={"https": "http://127.0.0.1:7890"}), \
                patch("urllib.request.proxy_bypass", side_effect=[False, True]):
            _connection("github.com")
            self.assertEqual(factory.call_args.args, ("127.0.0.1", 7890))
            factory.return_value.set_tunnel.assert_called_once_with("github.com", 443)
            _connection("github.com")
            self.assertEqual(factory.call_args.args, ("github.com",))
