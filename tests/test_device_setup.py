"""Local UI-only recovery and configuration reset; no real USB device."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from boardduet.backend import Backend
from boardduet.core import Fault
from boardduet.server import RESET_FILES, clear_configuration
from rkctl_remote import Client, ReplyError
from tests.fakes import LoaderTools
from tests.fixtures import enroll, listener
from tests.test_workstation import request


class Setup(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        self.tools = LoaderTools()
        self.b = Backend(self.root, self.tools)
        self.addCleanup(self.b.journal.db.close)
        self.b.configure({"adb": "ADB1"})
        self.b.discover(identify=True)
        self.loader = self.b.loader
        self.loader.interval = .002
        self.loader.adb_timeout = self.loader.loader_timeout = .06
        self.params = dict(board=self.b.cfg["board"], target="ADB1", confirm="loader:ADB1")

    def finish(self):
        worker = self.loader.worker
        if worker:
            worker.join(2)
        self.assertFalse(self.loader.worker)
        self.assertFalse(self.tools.writes)
        return self.loader.status

    def attempt(self):
        self.loader.start(self.params)
        return self.finish()

    def test_only_confirmed_manager_can_start_and_poll_cannot_repeat(self):
        with listener(self.b) as server:
            port = server.server_port
            token = enroll(server)
            for action in ("ui.bind_loader", "ui.reset.prepare", "ui.reset"):
                self.assertFalse(request(port, action, params=self.params)["ok"])
                self.assertEqual(request(port, action, server.secret, origin=False, params=self.params)["code"], "UNAUTHORIZED")
                with self.assertRaises(ReplyError) as denied:
                    Client(dict(port=port, token=server.secret), True).call(action, **self.params)
                self.assertEqual(denied.exception.response["code"], "DENIED")
                with self.assertRaises(Fault):
                    self.b.dispatch(action, self.params, remote=True)
                with self.assertRaises(Fault):
                    self.b.dispatch(action, self.params, peer="server")
            for key in self.params:
                r = request(port, "ui.bind_loader", token, params=dict(self.params, **{key: "OTHER"}))
                self.assertFalse(r["ok"])
            self.assertEqual(self.tools.operations, [])
            task = request(port, "ui.bind_loader", token, params=self.params)["result"]
            self.assertTrue(task["busy"])
            result = self.finish()
            self.assertEqual(result["phase"], "done", result)
            self.assertEqual(result["id"], task["id"])
            self.assertEqual(request(port, "doctor", token)["result"]["loader"], result)
            self.assertEqual(request(port, "ui.bind_loader", token, params=self.params)["code"], "ALREADY_BOUND")
        self.assertEqual(self.tools.operations, ["reboot loader", "rd"])
        self.assertEqual(json.loads(self.b.file.read_text())["rockusb"], "123")
        self.assertEqual(self.b.devices["identity"]["adb"], "ADB1")
        self.assertEqual(self.b.devices["rockusb"], [])

    def test_unrelated_device_tool_failure_and_existing_loader_never_reboot(self):
        self.tools.model = "other"
        self.assertEqual(self.attempt()["code"], "WRONG_MODEL")
        self.tools.model = "PhageStudio EScreen 1.91"
        for value in (self.tools.device, "unrecognized", "List of rockusb connected(1)"):
            self.tools.ld = value
            self.assertEqual(self.attempt()["phase"], "error")
        self.tools.ld = self.tools.empty
        self.tools.adb = "OTHER device"
        self.assertEqual(self.attempt()["code"], "TARGET_MISMATCH")
        self.assertEqual(self.tools.operations, [])

    def test_maskrom_unknown_multiple_unstable_or_missing_loader_never_reset(self):
        dev = self.tools.device
        for value in (dev.replace("Loader", "Maskrom"), dev.replace("Loader", "Rockusb"),
                      dev.replace("(1)", "(2)"), dev.replace("LocationID=123", ""), self.tools.empty):
            self.tools.loader = value
            self.tools.adb, self.tools.ld = self.tools.restored, self.tools.empty
            self.tools.operations.clear()
            self.assertEqual(self.attempt()["phase"], "error")
            self.assertEqual(self.tools.operations, ["reboot loader"])
            self.assertFalse(self.b.cfg["rockusb"])
        self.tools.operations.clear()
        self.tools.loader = dev
        self.tools.adb = self.tools.restored
        def change(args, **kwargs):
            result = self.tools(args, **kwargs)
            if args[1:] == ["ld"] and self.tools.operations:
                self.tools.ld = dev.replace("123", "456")
            return result
        self.b.run = change
        self.assertEqual(self.attempt()["code"], "TARGET_CHANGED")
        self.assertEqual(self.tools.operations, ["reboot loader"])

    def test_original_adb_must_disappear_and_return(self):
        def no_disconnect(args, **kwargs):
            result = self.tools(args, **kwargs)
            self.tools.adb = self.tools.restored
            return result
        self.b.run = no_disconnect
        self.assertEqual(self.attempt()["code"], "LOADER_TIMEOUT")
        self.assertEqual(self.tools.operations, ["reboot loader"])
        self.b.run = self.tools
        self.tools.ld, self.tools.restored = self.tools.empty, "OTHER device"
        self.assertEqual(self.attempt()["code"], "ADB_TIMEOUT")
        self.assertEqual(self.tools.operations, ["reboot loader", "reboot loader", "rd"])
        self.assertFalse(self.b.cfg["rockusb"])

    def test_same_adb_number_on_another_model_is_not_a_match(self):
        def replaced(args, **kwargs):
            result = self.tools(args, **kwargs)
            if args[1:] == ["rd"]:
                self.tools.model = "other"
            return result
        self.b.run = replaced
        self.assertEqual(self.attempt()["code"], "WRONG_MODEL")
        self.assertFalse(self.b.cfg["rockusb"])

    def test_exclusive_until_return_and_unknown_reboot_reply(self):
        entered, release = threading.Event(), threading.Event()
        def slow(args, **kwargs):
            result = self.tools(args, **kwargs)
            if args[-1] == "loader":
                entered.set()
                release.wait(2)
                raise Fault("TOOL_FAILED", "adbd disconnected")
            return result
        self.b.run = slow
        self.loader.start(self.params)
        try:
            self.assertTrue(entered.wait(1))
            with self.assertRaises(Fault):
                self.loader.start(self.params)
            with self.assertRaises(Fault):
                self.b.configure({"adb": "OTHER"})
            self.assertEqual(self.loader.status["phase"], "loader")
            self.assertFalse(self.b.cfg["rockusb"])
        finally:
            release.set()
        self.assertEqual(self.finish()["phase"], "done")
        self.assertEqual(self.tools.operations, ["reboot loader", "rd"])

    def test_reset_requires_same_session_same_config_and_both_confirmations(self):
        with listener(self.b) as server:
            server.reset_enabled = True
            token = enroll(server)
            port = server.server_port
            args = dict(board=self.b.cfg["board"])
            def prepare():
                return request(port, "ui.reset.prepare", token, params=args)["result"]["challenge"]
            def confirm(value, who=token, accept=True):
                reply = request(port, "ui.reset", who, params=dict(args, confirm=accept, challenge=value))
                self.assertEqual(reply["code"], "CONFIRM_REQUIRED")
            confirm("")
            first = prepare()
            confirm(first, server.auth._issue())
            confirm(first)
            confirm(prepare(), accept=False)
            second = prepare()
            self.b.configure({"baud": 115200})
            confirm(second)
            self.b.active = "job"
            self.assertEqual(request(port, "ui.reset.prepare", token, params=args)["code"], "DEVICE_BUSY")
            self.b.active = None
            self.assertFalse(server.reset_requested or self.b.stopping)
            self.assertTrue(self.b.file.exists())

    def test_clear_only_known_configuration_and_roll_back_on_failure(self):
        keep = self.root/"firmware.img"
        keep.write_bytes(b"firmware")
        blocker = self.root/"station.json"
        blocker.mkdir()
        with self.assertRaises(OSError):
            clear_configuration(self.root)
        self.assertTrue(blocker.is_dir())
        blocker.rmdir()
        for name in RESET_FILES:
            (self.root/name).write_text("private")
        clear_configuration(self.root)
        self.assertTrue(all(not (self.root/name).exists() for name in RESET_FILES))
        self.assertEqual(keep.read_bytes(), b"firmware")
        self.assertTrue((self.root/"jobs.sqlite").exists())
