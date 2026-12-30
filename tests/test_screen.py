"""Single-use, bound screenshot approvals. No real device or saved image."""
import base64
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from boardduet import screen
from boardduet.backend import Backend
from boardduet.core import Fault, ROOT
from tests.fakes import FakeTools, fake_frame
from tests.test_programs import request


@unittest.skipUnless(sys.platform == "linux", "Linux KMS test double")
class Hardware(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.adb = Path(tmp.name)/"adb"

    def capture(self, scenario):
        self.adb.write_text(f"""#!/usr/bin/env python3
import os,sys
assert sys.argv[1:] == ["-s","ADB1","shell","-T","-e","none","exec /usr/bin/python3 -I -S -B -"]
os.execl(sys.executable, "python3", "-I", "-B", "-S", "{ROOT}/tests/kms_fixture.py", "{scenario}")
""")
        self.adb.chmod(0o700)
        return screen.read_frame(self.adb, "ADB1", threading.Event())

    def test_current_scanout_not_unshown_padding(self):
        frame = self.capture("display")
        self.assertEqual(self.capture("implicit"), frame)
        self.assertEqual((frame["width"], frame["height"], frame["stride"]), (240, 536, 1024))
        self.assertEqual(base64.b64decode(frame["data"]), (b"\x01\x02\x03\x00"*240 + bytes(64))*536)

    def test_unsafe_or_ambiguous_display_never_returns_pixels(self):
        for mode, code in [("layers", "FRAME_LAYERS"), ("scaled", "FRAME_MODE"), ("tiled", "FRAME_MODE"),
                           ("flip", "FRAME_BUSY"), ("reused", "FRAME_BUSY"), ("blank", "FRAME_UNAVAILABLE"),
                           ("denied", "FRAME_PERMISSION"), ("model", "FRAME_MODE")]:
            with self.subTest(mode=mode), self.assertRaises(Fault) as error:
                self.capture(mode)
            self.assertEqual(error.exception.code, code)


class Consent(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Backend(Path(tmp.name), FakeTools())
        self.addCleanup(self.b.journal.db.close)
        self.b.cfg.update(board="test", adb="ADB1")
        self.grants = self.b.programs
        self.auth = self.grant("screen")
        self.reader = self.enterContext(patch("boardduet.screen.read_frame", side_effect=fake_frame))

    def grant(self, scope):
        grant = self.grants.open(request("test", scope), "compiler")
        key = grant["info"]["id"]
        self.grants.manage("program.approve", dict(id=key, board="test"))
        return dict(id=key, ticket=grant["ticket"])

    def call(self, op, key="first", session="agent", auth=None, **extra):
        req = dict(action="screen."+op, params=dict(board="test", request_id=key, **extra), v=1, session=session)
        return self.grants.rpc("program.invoke", dict(auth or self.auth, request=req))

    def decide(self, row, allow=True):
        return self.grants.manage("program.approve_screen" if allow else "program.reject_screen",
                                  dict(id=self.auth["id"], board="test", shot=row["id"]))

    def test_only_dedicated_authority_and_no_commands(self):
        for action in ("serial.tail", "adb.shell", "adb.pull", "adb.version", "transfer.request", "flash.plan"):
            req = dict(action=action, params=dict(board="test"), v=1, session="program")
            with self.assertRaises(Fault):
                self.grants.rpc("program.invoke", dict(self.auth, request=req))
        for scope in ("read", "version", "propose", "files"):
            with self.assertRaises(Fault):
                self.call("request", auth=self.grant(scope))
        for args in [dict(command="cat"), dict(path="/dev/fb0"), dict(recipient="keyboard"), dict(preview={})]:
            with self.assertRaises(Fault):
                self.call("request", **args)
        self.reader.assert_not_called()

    def test_approval_is_one_frame_for_one_session(self):
        req = self.call("request")
        with self.assertRaises(Fault):
            self.call("take")
        self.decide(req)
        for args in [dict(session="other"), dict(key="other")]:
            with self.assertRaises(Fault):
                self.call("take", **args)
        self.reader.assert_not_called()
        result = self.call("take")
        self.assertEqual(result["recipient"], "agent")
        self.assertEqual(self.call("status")["state"], "delivered")
        for op in ("take", "request"):
            with self.assertRaises(Fault):
                self.call(op)
        self.reader.assert_called_once()
        self.assertNotIn(result["sha256"], str(self.grants.summary()))
        self.assertNotIn("data", self.grants.summary()[0]["screen"])
        self.assertFalse(self.b.notices.messages())

    def test_deny_expiry_cancel_rebind_and_stale_approval(self):
        first = self.call("request")
        self.decide(first, False)
        self.assertEqual(self.call("status")["state"], "rejected")
        with self.assertRaises(Fault):
            self.call("take")
        self.call("request", "cancel")
        self.call("cancel", "cancel")
        self.call("request", "next")
        with self.assertRaises(Fault):
            self.decide(first)
        self.grants.grants[self.auth["id"]]["screen"].until = 0
        self.assertEqual(self.call("status", "next")["state"], "expired")
        last = self.call("request", "final")
        self.decide(last)
        self.b.cfg.update(adb="other")
        with self.assertRaises(Fault):
            self.call("take", "final")
        self.reader.assert_not_called()

    def test_revoke_during_io_and_discard_late_frame(self):
        started = threading.Event()
        def blocked(tool, target, cancelled):
            started.set()
            cancelled.wait(3)
            return fake_frame(tool, target, threading.Event())
        self.reader.side_effect = blocked
        self.decide(self.call("request"))
        with ThreadPoolExecutor() as executor:
            work = executor.submit(self.call, "take")
            self.assertTrue(started.wait(2))
            with self.assertRaises(Fault):
                self.call("take")
            self.grants.manage("program.revoke", dict(board="test", id=self.auth["id"]))
            with self.assertRaises(Fault):
                work.result(timeout=2)
        self.reader.assert_called_once()
        self.assertIsNone(self.grants.worker)

    def test_failed_read_also_consumes_approval(self):
        self.reader.side_effect = Fault("FRAME_BUSY", "changing")
        self.decide(self.call("request"))
        for _ in range(2):
            with self.assertRaises(Fault):
                self.call("take")
        self.reader.assert_called_once()
        self.assertEqual(self.call("status")["state"], "failed")
