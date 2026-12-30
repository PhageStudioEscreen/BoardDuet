"""GitHub sessions, remembered browser credentials and HTTP role separation."""
import contextlib
import http.client
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from boardduet.backend import Backend
from boardduet.core import Fault
from boardduet.web_auth import MAX_DEVICES, DEFAULT_REMEMBER, SESSION_SECONDS, WebAuth
from tests.fixtures import github_device, listener
from tests.test_workstation import request


class WebSessions(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.auth = WebAuth(self.root)
        self.address = "http://127.0.0.1:29191"
        self.token = self.login(self.auth)

    def login(self, auth):
        with patch.object(auth.github, "poll", return_value=dict(id=42, login="User")):
            return auth.github_login(self.address, dict(github="poll", challenge="test"), False)

    def test_fixed_deadline_restart_and_owner_reset(self):
        self.assertFalse(self.auth.device_path.exists())
        self.assertEqual((DEFAULT_REMEMBER * 60), 7 * 86400)
        start = 1900000000
        with patch("boardduet.web_auth.time.time", return_value=start):
            selector, cookie = self.auth.remember(self.token, self.address)
            record = self.auth.device_path.read_text()
            for secret in (selector, cookie, self.token, self.auth.account["seed"]):
                self.assertNotIn(secret, record)
            if os.name != "nt":
                self.assertEqual(self.auth.device_path.stat().st_mode & 0o777, 0o600)
        with patch("boardduet.web_auth.time.time", return_value=start + (DEFAULT_REMEMBER * 60) - 1):
            restored = WebAuth(self.root)
            self.assertFalse(restored.valid(self.token))
            resumed = restored.resume(self.address, selector, cookie)
            self.assertTrue(restored.valid(resumed))
            self.assertEqual(restored.resume(self.address, selector, cookie, resumed), resumed)
            self.assertEqual(self.auth.device_path.read_text(), record)
            # Even binding the same GitHub identity after a reset rotates the seed.
            self.auth.account_path.unlink()
            self.login(WebAuth(self.root))
            with self.assertRaises(Fault):
                WebAuth(self.root).resume(self.address, selector, cookie)
        with patch("boardduet.web_auth.time.time", return_value=start + (DEFAULT_REMEMBER * 60)):
            self.assertFalse(restored.valid(resumed))
            with self.assertRaises(Fault):
                restored.resume(self.address, selector, cookie)

    def test_device_isolation_and_expired_short_session(self):
        grant = self.auth.remember(self.token, self.address)
        other = self.login(self.auth)
        second = self.auth.remember(other, self.address)
        for origin, selector, cookie in [
            ("http://localhost:29191", *grant), ("http://127.0.0.1:29204", *grant),
            (self.address, grant[0], second[1]), (self.address, None, grant[1]),
            (self.address, grant[0], ""), (self.address, "", ""),
        ]:
            with self.assertRaisesRegex(Fault, "失效"):
                self.auth.resume(origin, selector, cookie)
        self.assertFalse(self.auth.valid(grant[1]))
        self.assertFalse(self.auth.valid(grant[0]))
        with patch("boardduet.web_auth.time.monotonic", return_value=10**10 + SESSION_SECONDS):
            self.assertFalse(self.auth.valid(self.token))
            token = self.auth.resume(self.address, *grant)
            tab = self.auth.resume(self.address, *grant)
            self.auth.logout(token)
            self.assertFalse(self.auth.valid(tab))
        restart = WebAuth(self.root)
        with self.assertRaises(Fault):
            restart.resume(self.address, *grant)
        self.assertTrue(restart.valid(restart.resume(self.address, *second)))

    def test_browser_terms_are_fixed_and_permanent_is_revocable(self):
        start = 1900000000
        for days in (1, 7, 30, 365, 0):
            with patch("boardduet.web_auth.time.time", return_value=start):
                grant = self.auth.remember(self.token, self.address, days * 1440)
                restart = WebAuth(self.root)
            with patch("boardduet.web_auth.time.time", return_value=start + (days or 3650) * 86400):
                if days:
                    with self.assertRaises(Fault):
                        restart.resume(self.address, *grant)
                else:
                    resumed = restart.resume(self.address, *grant)
                    self.assertTrue(restart.permanent(resumed))
                    self.assertTrue(restart.logout(resumed))
                    with self.assertRaises(Fault):
                        restart.resume(self.address, *grant)
        for bad in (True, -1, "0", 30, 120, 21600):
            with self.assertRaises(Fault):
                self.auth.remember(self.token, self.address, bad)

    def test_device_limit_and_damaged_file(self):
        with patch("boardduet.web_auth.MAX_DEVICES", min(MAX_DEVICES, 2)):
            first = self.auth.remember(self.token, self.address)
            for _ in range(2):
                session = self.login(self.auth)
                self.auth.remember(session, self.address)
        self.assertFalse(self.auth.valid(self.token))
        with self.assertRaises(Fault):
            self.auth.resume(self.address, *first)
        self.auth.device_path.write_bytes(b"invalid json")
        clean = WebAuth(self.root)
        self.assertFalse(clean.devices)
        self.assertFalse(clean.setup)
        self.assertTrue(clean.valid(self.login(clean)))

    def test_only_management_origin_can_resume(self):
        backend = Backend(self.root)
        self.addCleanup(backend.journal.db.close)
        with listener(backend) as local, listener(backend, guest=29193) as guest:
            origin = local.launch_url().rstrip("/")
            def post(data, service=local, source=origin, cookie="", ui=True):
                headers = {"Origin": source, "Cookie": cookie}
                if ui:
                    headers["X-RK-UI"] = "1"
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", service.server_port)) as conn:
                    conn.request("POST", "/unlock", json.dumps(dict(v=1, **data)), headers)
                    reply = conn.getresponse()
                    return reply.headers, json.loads(reply.read())

            for bad in (dict(password="old"), dict(setup=True, password="old"), dict(password="old", github="start")):
                headers, rejected = post(dict(bad, remember=True))
                self.assertEqual(rejected["code"], "GITHUB_REQUIRED")
                self.assertNotIn("Set-Cookie", headers)
            options = dict(github="poll", challenge="test", remember=True)
            with github_device(local, login="User"):
                with patch("boardduet.web_auth.atomic_json", side_effect=PermissionError):
                    headers, fallback = post(options)
                    self.assertTrue(local.auth.valid(fallback["result"]))
                    self.assertNotIn("Set-Cookie", headers)
                    self.assertNotIn("X-RK-Device", headers)
                headers, reply = post(options)
            self.assertTrue(reply["ok"])
            cookie = headers["Set-Cookie"].split(";")[0]
            self.assertIn("Max-Age=604800", headers["Set-Cookie"])
            resume = dict(resume=True, device=headers["X-RK-Device"])
            for options in (dict(source="https://untrusted.invalid"), dict(ui=False),
                            dict(service=guest, source="http://127.0.0.1:29193")):
                self.assertFalse(post(resume, cookie=cookie, **options)[1]["ok"])
            hdr, resumed = post(resume, cookie=cookie)
            self.assertNotIn("Set-Cookie", hdr)
            self.assertTrue(request(local.server_port, "doctor", resumed["result"])["ok"])
            hdr, logout = post(dict(logout=True, device=resume["device"]), cookie=cookie)
            self.assertIn("Max-Age=0", hdr["Set-Cookie"])
            self.assertTrue(logout["ok"])
            self.assertFalse(post(resume, cookie=cookie)[1]["ok"])
            self.assertFalse(local.auth.valid(reply["result"]))
