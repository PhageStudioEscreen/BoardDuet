"""Local-only configuration handoff. No device, flash tool, or real user settings."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from boardduet import firmware_settings as host
from boardduet.backend import Backend
from rkctl_remote import Client, ReplyError
from tests.fakes import FakeTools
from tests.fixtures import enroll, listener
from tests.test_workstation import request

if sys.platform == "linux":
    from boardduet import firmware_device as device


class WorkstationSettings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.b = Backend(self.root)
        self.addCleanup(self.b.journal.db.close)
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1")
        self.params = dict(adb="ADB1", board=self.b.cfg["board"], op="backup", kind="wlan", confirm="backup:wlan")

    def test_manager_only_exact_confirmation_and_device(self):
        with listener(self.b) as service, patch.object(host, "exchange") as exchange:
            port = service.server_port
            action = "ui.firmware.settings"
            self.assertFalse(request(port, action, params=self.params)["ok"])
            token = enroll(service)
            with self.assertRaises(ReplyError) as exc:
                Client(dict(port=port, token=service.secret), True).call(action, **self.params)
            self.assertEqual(exc.exception.response["code"], "DENIED")
            for changes, code in (({"kind": "sources"}, "BAD_INPUT"), ({"path": "/"}, "BAD_INPUT"),
                                  ({"adb": "other"}, "TARGET_CHANGED"), ({"confirm": True}, "BAD_INPUT"),
                                  ({"op": "restore", "confirm": "restore:wlan"}, "NO_RECEIPT")):
                result = request(port, action, token, params=dict(self.params, **changes))
                self.assertEqual(result["code"], code)
            self.b.active = "flash"
            self.assertEqual(request(port, action, token, params=self.params)["code"], "DEVICE_BUSY")
            exchange.assert_not_called()

    def test_no_receipt_to_browser_no_blind_replay(self):
        with listener(self.b) as service, patch.object(host, "exchange") as exchange:
            token = enroll(service)
            def run(op):
                return request(service.server_port, "ui.firmware.settings", token,
                               params=dict(self.params, op=op, confirm=op+":wlan"))
            exchange.side_effect = ["a"*64, "sensitive device error", "RESTORED"]
            result = run("backup")
            self.assertEqual(result["result"], {"status": "saved"})
            self.assertNotIn("a"*64, str(result))
            failed = run("restore")
            self.assertEqual(failed["code"], "UNKNOWN")
            self.assertNotIn("sensitive", str(failed))
            self.assertEqual(exchange.call_args.args[-1], "a"*64)
            self.assertEqual(run("restore")["result"], {"status": "restored"})
            self.assertEqual(run("restore")["code"], "NO_RECEIPT")
            self.assertEqual(exchange.call_count, 3)


@unittest.skipUnless(sys.platform == "linux", "Linux device recipe")
class DeviceSettings(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for d in ("userdata", "userdata/pgs", "userdata/pgs/backups", "userdata/pgs/cache", "etc", "etc/pgs", "run"):
            (self.root/d).mkdir(mode=0o700)
        self.cid = "1"*32
        self.factory = b"factory defaults"
        self.enterContext(patch.object(device, "DEFAULT_WLAN", hashlib.sha256(self.factory).hexdigest()))
        self.target = self.root/"etc/wpa_supplicant.conf"
        self.network = b"synthetic profile"
        self.target.write_bytes(self.network)
        self.snapshot = self.root/"userdata/pgs/backups/boardduet-v1-wlan"

    def migrate(self, receipt="", kind="wlan"):
        return device.migrate(self.root, self.cid, kind, receipt)

    def test_roundtrip_only_fills_factory_defaults(self):
        token = self.migrate()
        self.assertEqual(self.snapshot.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.migrate(token), "SAME")
        self.target.write_bytes(b"new configuration")
        with self.assertRaisesRegex(device.Refused, "CHANGED"):
            self.migrate(token)
        self.assertEqual(self.target.read_bytes(), b"new configuration")
        self.target.write_bytes(self.factory)
        with self.assertRaisesRegex(device.Refused, "NO_CONFIG"):
            self.migrate()
        self.assertEqual(self.migrate(token), "RESTORED")
        self.assertEqual(self.target.read_bytes(), self.network)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.snapshot.exists())

    def test_reject_wrong_device_or_corruption(self):
        token = self.migrate()
        self.target.write_bytes(self.factory)
        with self.assertRaisesRegex(device.Refused, "MISMATCH"):
            device.migrate(self.root, "2"*32, "wlan", token)
        self.snapshot.write_bytes(self.snapshot.read_bytes()+b"changed")
        with self.assertRaisesRegex(device.Refused, "MISMATCH"):
            self.migrate(token)
        self.assertEqual(self.target.read_bytes(), self.factory)

    def test_never_follow_links_or_public_backups(self):
        self.snapshot.symlink_to(self.target)
        with self.assertRaisesRegex(device.Refused, "UNSAFE"):
            self.migrate()
        self.snapshot.unlink()
        self.snapshot.parent.chmod(0o755)
        with self.assertRaisesRegex(device.Refused, "UNSAFE"):
            self.migrate()
        self.assertEqual(self.target.read_bytes(), self.network)

    def test_busy_and_interrupted_write(self):
        import fcntl
        with (self.root/"run/pgs-wlan0.lock").open("wb") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.migrate()
        (self.root/"run/pgs-radio").mkdir(mode=0o700)
        with (self.root/"run/pgs-radio/wlan.lock").open("wb") as radio:
            fcntl.flock(radio, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.migrate()
        token = self.migrate()
        self.target.write_bytes(self.factory)
        with patch("os.fsync", side_effect=OSError("no space")), self.assertRaises(OSError):
            self.migrate(token)
        self.assertEqual(self.target.read_bytes(), self.factory)
        self.assertEqual(self.migrate(token), "RESTORED")

    @unittest.skipUnless(os.getenv("ESCREEN_TEST_CLI"), "optional package manager integration")
    def test_sources_use_real_pgs_parser_and_lock(self):
        import fcntl
        tools = Path(os.environ["ESCREEN_TEST_CLI"]).resolve().parent
        with patch.object(sys, "path", [str(tools), *sys.path]):
            key = self.root/"usr/lib/pgs/tools/pgs_pkg/official.pub"
            key.parent.mkdir(parents=True)
            key.write_bytes((tools/"pgs_pkg/official.pub").read_bytes())
            target = self.root/"etc/pgs/sources.json"
            config = b'{"official_enabled":false,"sources":[]}'
            target.write_bytes(config)
            token = self.migrate(kind="sources")
            target.unlink()
            with (self.root/"userdata/pgs/cache/.lock").open("ab") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    self.migrate(token, "sources")
            self.assertFalse(target.exists())
            key.write_bytes(b"other")
            with self.assertRaisesRegex(device.Refused, "MISMATCH"):
                self.migrate(token, "sources")
            key.write_bytes((tools/"pgs_pkg/official.pub").read_bytes())
            target.write_bytes(b'{"sources":[]}')
            with self.assertRaisesRegex(device.Refused, "CHANGED"):
                self.migrate(token, "sources")
            target.unlink()
            self.assertEqual(self.migrate(token, "sources"), "RESTORED")
            self.assertEqual(target.read_bytes(), config)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            target.write_bytes(b'{"sources":"invalid"}')
            with self.assertRaises(ValueError):
                self.migrate(kind="sources")
