"""No real GitHub credentials or network calls in these tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from boardduet.core import Fault
from boardduet.web_auth import WebAuth
from tests.fixtures import legacy_password


class GithubSessions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin = "http://127.0.0.1:29191"
        self.client = "BoardDuet_test"
        self.github = patch("boardduet.github_login.github").start()
        self.addCleanup(patch.stopall)
        self.clock = patch("boardduet.github_login.time.monotonic", return_value=1000).start()
        self.code = dict(device_code="private-device", user_code="ABCD-EFGH", interval=5, expires_in=900)
        self.grant = dict(access_token="private-oauth")
        self.profile = dict(login="developer", id=42, email="private@example.org")

    def configured(self):
        with patch.dict(os.environ, BOARDDUET_GITHUB_CLIENT_ID=self.client):
            return WebAuth(self.root)

    def test_default_client_and_no_local_signup(self):
        with patch.dict(os.environ, BOARDDUET_GITHUB_CLIENT_ID=""):
            auth = WebAuth(self.root)
        self.assertTrue(auth.setup)
        self.assertFalse((self.root/"web-password.hash").exists())
        self.github.side_effect = [self.code, Fault("GITHUB_UNAVAILABLE", "offline"), self.grant, self.profile]
        poll = self.start(auth)
        self.assertEqual(self.github.call_args.args, ("device/code", {"client_id": "Ov23liwFQztEvrirlFSi"}))
        self.assertEqual(self.finish(auth, poll), {"wait": 5, "retry": True})
        self.assertTrue(auth.valid(self.finish(auth, poll)))
        self.assertEqual(self.github.call_args_list[1], self.github.call_args_list[2])

    def start(self, auth):
        self.clock.return_value += 6
        response = auth.github_login(self.origin, {"github": "start"}, False)
        self.assertEqual(response["user_code"], self.code["user_code"])
        self.assertNotIn("private-device", json.dumps(response))
        return {"github": "poll", "challenge": response["challenge"]}

    def finish(self, auth, data):
        self.clock.return_value += 6
        return auth.github_login(self.origin, data, False)

    def test_owner_enrollment_rename_and_no_password_or_token(self):
        auth = self.configured()
        self.assertTrue(auth.setup)
        with self.assertRaises(Fault):
            auth.github_login(self.origin, {"github": "start"}, True)
        self.github.side_effect = [self.code, self.grant, self.profile]
        poll = self.start(auth)
        self.assertEqual(self.github.call_args.args, ("device/code", {"client_id": self.client}))
        token = self.finish(auth, poll)
        self.assertTrue(auth.valid(token))
        self.assertFalse(auth.setup)
        self.assertEqual(self.github.call_args.kwargs, {"token": "private-oauth"})
        for hidden in ("private-device", "private-oauth", "private@example.org", token):
            self.assertNotIn(hidden, auth.account_path.read_text())
        with self.assertRaises(Fault):
            self.finish(auth, poll)
        device = auth.remember(token, self.origin)
        restored = WebAuth(self.root)
        self.assertFalse(restored.setup)
        self.assertTrue(restored.valid(restored.resume(self.origin, *device)))
        self.github.side_effect = [self.code, self.grant, dict(self.profile, id=43)]
        with self.assertRaisesRegex(Fault, "已绑定"):
            self.finish(restored, self.start(restored))
        self.github.side_effect = [self.code, self.grant, dict(self.profile, login="renamed")]
        self.finish(restored, self.start(restored))
        self.assertEqual(WebAuth(self.root).account["login"], "renamed")

    def test_upgrade_forgets_legacy_credentials_without_requiring_them(self):
        legacy_password(self.root, "password")
        (self.root/"web-devices.json").write_text(json.dumps({"a"*64: "permanent"}))
        auth = self.configured()
        self.assertTrue(auth.setup)
        self.assertFalse((self.root/"web-password.hash").exists() or auth.device_path.exists())
        self.assertFalse(auth.devices)
        self.github.assert_not_called()
        self.github.side_effect = [self.code, self.grant, self.profile]
        token = self.finish(auth, self.start(auth))
        self.assertTrue(auth.valid(token))
        device = auth.remember(token, self.origin)
        legacy_password(self.root, "stale")
        restored = WebAuth(self.root)
        self.assertFalse((self.root/"web-password.hash").exists())
        self.assertEqual(restored.account["id"], self.profile["id"])
        self.assertTrue(restored.valid(restored.resume(self.origin, *device)))

    def test_pending_slow_down_timeout_and_denial(self):
        auth = self.configured()
        self.github.side_effect = [self.code, dict(error="authorization_pending"), dict(error="slow_down"),
                                   dict(error="access_denied"), self.code]
        poll = self.start(auth)
        with self.assertRaises(Fault):
            auth.github_login("http://localhost:1234", poll, False)
        self.assertEqual(auth.github_login(self.origin, poll, False), {"wait": 5})
        self.assertEqual(self.github.call_count, 1)
        self.assertEqual(self.finish(auth, poll), {"wait": 5})
        self.assertEqual(self.finish(auth, poll), {"wait": 10})
        self.clock.return_value += 10
        with self.assertRaisesRegex(Fault, "取消"):
            self.finish(auth, poll)
        poll = self.start(auth)
        self.clock.return_value += 901
        with self.assertRaises(Fault):
            self.finish(auth, poll)
        self.assertTrue(auth.setup)
        self.assertFalse(auth.account_path.exists())
