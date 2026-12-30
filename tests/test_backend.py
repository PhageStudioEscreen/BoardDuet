"""Offline regression tests. Never open a physical port or invoke a device tool."""
import argparse
import base64
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import rkctl
import rkctl_remote
from boardduet import pairing
from boardduet.backend import Backend
from boardduet.core import (
    Fault,
    commands,
    decode,
    digest,
    instance_lock,
    invoke,
    ordered,
    parse_devices,
    parse_getvar,
    parse_parameter,
    rock_targets,
    scan,
)
from boardduet.server import Listener
from boardduet.storage import inside
from rkctl_remote import Client, ReplyError
from tests.fakes import PARAMETER, FakeTools, fake_adb_console


class Logic(unittest.TestCase):
    def test_parameter_layout_and_flags(self):
        self.assertEqual(parse_parameter(PARAMETER), ["uboot", "boot", "rootfs", "userdata"])
        self.assertEqual(parse_parameter(
            "\ufeff# CMDLINE: mtdparts=old:-(wrong)\n"
            "CMDLINE: console=ttyS0 blkdevparts=mmcblk0: 8M@4M(boot_a:bootable),\\\n"
            "  64M(vendor-data)ro, -(rootfs:grow) root=/dev/mmcblk0p3\n"
            "uuid:rootfs=abc (ignored)"), ["boot_a", "vendor-data", "rootfs"])
        for bad in ("", "uuid:rootfs=abc (boot)", "CMDLINE: mtdparts=dev:",
                    "mtdparts=dev:8M(boot),broken", "mtdparts=dev:8M(boot),-(boot)"):
            with self.subTest(bad=bad), self.assertRaises(Fault):
                parse_parameter(bad)

    def test_order_and_exclusion(self):
        self.assertEqual(ordered("rockusb", ["rootfs", "boot", "loader"]), ["loader", "boot", "rootfs"])
        for parts in (["update", "boot"], ["erase", "loader"], [], ["boot", "boot"]):
            with self.assertRaises(Fault):
                ordered("rockusb", parts)
        with self.assertRaises(Fault):
            ordered("fastboot", ["recovery"])
        self.assertEqual(commands("rockusb", "tool", "a", {"update": "u.img"}, True),
                         [("update", ["tool", "uf", "u.img"])])
        self.assertEqual(commands("rockusb", "tool", "a", {"erase": "l.bin"}, True),
                         [("erase", ["tool", "ef", "l.bin"])])
        self.assertEqual(commands("fastboot", "fb", "s", {"boot": "b"}, True)[-1],
                         ("reboot", ["fb", "-s", "s", "reboot"]))

    def test_parsers(self):
        self.assertEqual(parse_getvar(FakeTools().sizes), {"boot": 1048576, "uboot": 1234})
        self.assertEqual(parse_getvar("FAILED"), {})
        self.assertEqual(rock_targets("List of rockusb connected(0)"), [])
        self.assertEqual(rock_targets("connected(2)\nDevNo=1 LocationID=1 Mode=Loader"), ["", ""])
        self.assertEqual(rock_targets("unknown"), [])
        self.assertEqual(parse_devices("foo\toffline\nbar\tunauthorized\n")[1]["state"], "unauthorized")
        self.assertEqual(decode("测试".encode("gbk")), "测试")

    def test_failed_with_exit_zero(self):
        with self.assertRaisesRegex(Fault, "FAILED"):
            invoke([sys.executable, "-c", "print('FAILED (remote)')"], log=lambda line: None)

    def test_device_flags_are_not_client_options(self):
        with patch.object(sys, "argv", ["rkctl", "adb", "shell", "--json", "--", "tool", "--version"]):
            self.assertEqual(rkctl_remote.parse_args(False).args, ["tool", "--version"])

    @unittest.skipUnless(os.name == "nt", "Windows mutex")
    def test_lock(self):
        # Exercise exactly the same mutex semantics without locking the real bench.
        with patch("boardduet.core.INSTANCE_MUTEX", rf"Local\RKBenchTest-{os.getpid()}"):
            with instance_lock():
                with self.assertRaisesRegex(Fault, "运行"):
                    with instance_lock():
                        self.fail("second instance")


class Integration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.fake = FakeTools()
        self.b = Backend(self.root, self.fake)
        self.b.cfg.update(source=str(self.root), board="fixture", adb="ADB1", fastboot="FB1",
                          rockusb="123", agent_control=False, agent_parts=[], expires=0)
        for file in ("BOOT.img", "uboot.img", "MiniLoaderAll.bin"):
            (self.root / file).write_bytes(file.encode())

    def tearDown(self):
        if self.fake.wait:
            self.fake.wait.set()
        self.finish()
        self.b.journal.db.close()
        self.tmp.cleanup()

    def finish(self):
        until = time.monotonic() + 5
        while self.b.active and time.monotonic() < until:
            time.sleep(.01)
        self.assertFalse(self.b.active)

    def call(self, action, remote=False, **p):
        return self.b.dispatch(action, dict(board="fixture", **p), remote)

    def plan(self, mode="fastboot", parts=None, **extra):
        return self.call("flash.plan", mode=mode, parts=parts or ["boot"], **extra)

    def submit(self, plan, key="unique", remote=False):
        return self.call("flash.run", plan=plan["plan_id"], confirm=plan["plan_id"],
                         request_id=key, remote=remote)

    def test_scan_and_manifest(self):
        self.assertIn("boot", scan(self.root))
        build = self.root / "build1"
        build.mkdir()
        data = build / "boot.img"
        data.write_bytes(b"abc")
        info = {"build": "build1", "images": {"boot": {"file": "boot.img", "size": 3, "sha256": digest(data)}}}
        (build / "manifest.json").write_text(json.dumps(info))
        self.b.configure(dict(agent_propose=True, minutes=1440))
        self.plan(remote=True, build="build1")
        data.write_bytes(b"bcd")
        with self.assertRaisesRegex(Fault, "摘要"):
            self.plan(remote=True, build="build1")
        with self.assertRaises(Fault):
            inside(build, "../BOOT.img")
        with self.assertRaises(Fault):
            self.plan("rockusb", ["parameter"])
        with self.assertRaisesRegex(Fault, "未回退"):
            self.plan(overrides={"boot": str(self.root / "gone.img")})

    def test_custom_image_only_applies_to_selected_plan(self):
        custom = self.root / "alternate.img"
        custom.write_bytes(b"alternate boot")
        first = self.plan(overrides={"boot": str(custom)})
        self.assertEqual(first["images"]["boot"]["artifact_id"], digest(custom))
        self.assertEqual(self.plan()["images"]["boot"]["artifact_id"], digest(self.root / "BOOT.img"))
        self.assertFalse(self.fake.writes)

    def test_parameter_drives_both_flash_panels(self):
        with self.assertRaisesRegex(Fault, "未找到 parameter"):
            self.call("flash.scan", mode="rockusb")
        (self.root / "Parameter.TXT").write_text(PARAMETER, encoding="utf-8-sig")
        (self.root / "update.img").write_bytes(b"not a partition")
        (self.root / "oem.img").write_bytes(b"absent from parameter")
        for mode in ("rockusb", "fastboot"):
            layout = self.call("flash.scan", mode=mode)
            self.assertEqual(list(layout), ["parameter", "uboot", "boot", "rootfs", "userdata"])
            self.assertEqual([k for k, v in layout.items() if v["checked"]], ["boot", "rootfs"])
            self.assertEqual(layout["parameter"]["supported"], mode == "rockusb")
            self.assertEqual(layout["boot"]["name"], "BOOT.img")
            self.assertNotIn("path", layout["rootfs"])
            self.assertNotIn("erase", layout)
            self.assertNotIn("loader", layout)
        self.assertFalse(self.fake.writes)

    def test_custom_parameter_changed_or_unlisted(self):
        custom = self.root / "board-layout.txt"
        custom.write_text(PARAMETER.replace("0x00300000", "0x00400000").replace("0x0030a000", "0x0040a000"))
        with self.assertRaisesRegex(Fault, "229"):
            self.call("flash.scan", mode="rockusb", parameter_path=str(custom))
        custom.write_text(PARAMETER)
        overrides = dict(parameter_path=str(custom))
        layout = self.call("flash.scan", mode="rockusb", **overrides)
        self.assertTrue(layout["boot"]["supported"])
        overrides["parameter_sha256"] = layout["parameter"]["sha256"]
        plan = self.plan("rockusb", ["boot", "parameter"], **overrides)
        self.assertEqual(plan["images"]["parameter"]["artifact_id"], digest(custom))
        with self.assertRaisesRegex(Fault, "不在当前 parameter"):
            self.plan("rockusb", ["trust"], **overrides)
        custom.write_text(PARAMETER + "# changed")
        with self.assertRaisesRegex(Fault, "重新扫描"):
            self.plan("rockusb", ["boot"], **overrides)
        self.assertFalse(self.fake.writes)

    def test_timeline_survives_serial_flood_and_legacy_shell_records(self):
        j = self.b.journal
        start = j.cursor()
        j.add("error", "do not lose", "job-1")
        j.add("input", "Agent/a 发送 6 字节")
        j.add("system", "Agent/a 获得串口输入权")
        j.add("adb", "Agent/a · adb.shell")
        with patch("boardduet.events.SERIAL_CACHE_EVENTS", 50), patch("boardduet.events.EVENT_HISTORY", 10):
            for i in range(150):
                j.add("serial", str(i))
        self.assertEqual([e["text"] for e in self.call("events", after=start)["events"]], ["do not lose"])
        self.assertEqual([e["text"] for e in j.live(None)["events"] if e["job"]], ["do not lose"])
        latest = j.live(start)
        self.assertEqual(latest["events"][0]["text"], "do not lose")
        self.assertEqual(latest["events"][-1]["text"], "149")
        self.assertTrue(latest["gap"])
        j.add("serial", "tail")
        self.assertEqual([e["text"] for e in j.live(latest["cursor"])["events"]], ["tail"])
        self.assertEqual(self.call("serial.tail", lines=1)["text"][-4:], "tail")

    def test_shell_and_serial_input_do_not_generate_timeline_events(self):
        before = self.b.journal.cursor()
        self.b.term.device = io.BytesIO()
        self.call("serial.send", text="version")
        self.assertIn("6.1.test", self.call("adb.shell", args=["uname", "-r"])["text"])
        self.assertEqual(self.b.journal.cursor(), before)
        self.assertFalse(self.call("events", after=before)["events"])

    def test_retention_counts_events_not_serial_sequence_numbers(self):
        journal = self.b.journal
        with patch("boardduet.events.EVENT_HISTORY", 3):
            for i in range(3):
                journal.add("flash", str(i))
            for _ in range(12):
                journal.add("serial", "uart")
            journal.until_trim = 1
            journal.add("error", "last")
        self.assertEqual([e["text"] for e in self.call("events")["events"]], ["1", "2", "last"])
        self.assertEqual(len(journal.read(kind="serial")["events"]), 12)

    def test_job_idempotence_snapshot_and_verify(self):
        plan = self.plan(reboot=True)
        self.assertFalse(self.fake.writes)
        (self.root / "BOOT.img").write_bytes(b"newer build")
        job = self.submit(plan)
        self.assertEqual(self.submit(plan)["job_id"], job["job_id"])
        self.finish()
        self.assertEqual(len(self.fake.writes), 2)
        self.assertEqual(Path(self.fake.writes[0][-1]).read_bytes(), b"BOOT.img")
        self.assertEqual(self.call("job.find", request_id="unique")["done"], ["boot", "reboot"])
        self.b.journal.add("serial", "login:")
        self.assertTrue(self.call("job.verify", job=job["job_id"], version="6.1.test")["match"])
        with self.assertRaisesRegex(Fault, "版本"):
            self.call("job.verify", job=job["job_id"], version="wrong")
        self.assertEqual(self.call("job.get", job=job["job_id"])["state"], "succeeded")
        with self.assertRaises(Fault):
            self.submit(self.plan())

    def test_verify_needs_reboot_and_fresh_output(self):
        old = self.submit(self.plan())
        self.finish()
        with self.assertRaisesRegex(Fault, "未执行重启"):
            self.call("job.verify", job=old["job_id"])
        self.fake.wait = threading.Event()
        self.fake.started.clear()
        job = self.submit(self.plan(reboot=True), "next")
        self.assertTrue(self.fake.started.wait(2))
        self.b.journal.add("serial", "login:")
        self.fake.wait.set()
        self.finish()
        with self.assertRaisesRegex(Fault, "未在限定时间"):
            self.call("job.verify", job=job["job_id"], timeout=.05)
        self.assertEqual(self.call("job.get", job=job["job_id"])["verification"]["code"], "TIMEOUT")
        self.assertTrue(self.call("job.verify", job=job["job_id"], text="", version="6.1.test")["match"])

    def test_discovery_reports_modes_and_typed_errors(self):
        for mode, expected in (("Mode=Loader", "loader"), ("Mode=Maskrom", "maskrom"),
                               ("Rockusb SN=Loader", "unknown")):
            self.fake.ld = "List of rockusb connected(1)\nDevNo=1 LocationID=123 " + mode
            row = self.call("devices.list")["rockusb"][0]
            self.assertEqual((row["mode"], row["state"]), (expected, "rockusb"))
        self.fake.ld = "connected(2)\nDevNo=1 LocationID=123 Mode=Loader"
        self.assertEqual(self.call("devices.list")["rockusb"], [dict(id="", mode="unknown", state="rockusb")]*2)

        def failing(args, **kwargs):
            if args[1] == "ld":
                raise Fault("TOOL_UNAVAILABLE", "missing tool")
            raise Fault("TOOL_FAILED", "LIBUSB_ERROR_ACCESS")

        self.b.run = failing
        with patch("boardduet.backend.sys.platform", "linux"):
            result = self.call("devices.list")
        self.assertEqual(result["adb_code"], "USB_PERMISSION")
        self.assertEqual(result["rockusb_code"], "TOOL_UNAVAILABLE")
        self.assertEqual(result["adb"], [])
        self.assertFalse(self.fake.writes)

    def test_detected_identity_requires_one_online_binding(self):
        self.fake.model = "PhageStudio EScreen 1.91\x00\r\n"
        with patch.object(self.b, "run", wraps=self.fake) as calls:
            for line in ("", "ADB1 offline", "ADB1 unauthorized", "OTHER device", "ADB1 device\nADB1 device"):
                self.fake.adb = line
                self.assertNotIn("identity", self.call("devices.list", adb_only=True))
            self.assertFalse(any("shell" in c.args[0] for c in calls.call_args_list))
        self.fake.adb = "ADB1 device model:Other_Device"
        self.assertEqual(self.call("devices.list")["identity"], {"adb":"ADB1", "model":"PhageStudio EScreen 1.91"})
        self.fake.model = "invalid\noutput"
        self.assertEqual(self.b.target("adb", update_adb=True), "ADB1")
        self.assertEqual(self.b.devices["identity"]["model"], "Other Device")
        self.fake.adb = "ADB1 offline"
        with self.assertRaises(Fault):
            self.b.target("adb", update_adb=True)
        self.assertNotIn("identity", self.b.devices)
        self.fake.adb = "ADB1 device"
        self.fake.model = "Test panel"
        self.assertEqual(self.call("devices.list")["identity"]["model"], "Test panel")
        self.b.configure(dict(adb="OTHER"))
        self.assertNotIn("identity", self.call("doctor")["devices"])

    def test_agent_terms_permanent_revocation_and_expiry(self):
        for minutes in (True, None, -1, 1, 30, 120, 480, 1441, "1440"):
            with self.assertRaises(Fault):
                self.b.configure(dict(agent_mode="full", minutes=minutes))
        with self.assertRaises(Fault):
            self.b.configure(dict(minutes=0))
        for days in (1, 7, 30, 365):
            cfg = self.b.configure(dict(agent_mode="full", minutes=days * 1440))
            self.assertAlmostEqual(cfg["expires"], time.time() + days * 86400, delta=2)
            self.assertTrue(self.b.status()["control"])
            with patch("time.time", return_value=cfg["expires"]):
                self.assertFalse(self.b.status()["control"] or self.b.can_stage())
        cfg = self.b.configure(dict(agent_mode="full", minutes=0))
        self.assertIsNone(cfg["expires"])
        self.b.journal.db.close()
        self.b = Backend(self.root, self.fake)
        with patch("time.time", return_value=time.time() + 10*365*86400):
            self.assertTrue(self.b.status()["control"] and self.b.can_stage())
        self.b.configure(dict(agent_mode="read", minutes=0))
        self.assertEqual(self.b.cfg["expires"], 0)
        self.assertFalse(self.b.status()["control"] or self.b.can_stage())
        self.b.configure(dict(agent_propose=True, minutes=0))
        self.assertTrue(self.b.can_stage())
        plan = self.proposal("permanent-test")
        self.assertAlmostEqual(self.b.pending[plan["plan"]]["expires"], time.time()+900, delta=3)
        self.b.configure(dict(adb="OTHER"))
        self.assertFalse(self.b.can_stage() or self.b.pending)
        self.b.configure(dict(agent_mode="ask", minutes=0))
        self.b.clear_access()
        self.assertFalse(self.b.can_stage() or self.b.status()["agent_ask"])

    def test_first_run_binding_requires_fresh_and_unique_confirmation(self):
        self.b.cfg.update(adb="", agent_propose=True, expires=time.time()+60)
        params = dict(target="ADB1", confirm="ADB1")
        self.assertFalse(self.call("doctor", remote=True)["can_bind_adb"])
        with self.assertRaises(Fault):
            self.call("devices.bind_adb", **params)  # No previous detection.
        self.call("devices.list")
        with self.assertRaisesRegex(Fault, "接板电脑"):
            self.call("devices.bind_adb", remote=True, **params)
        with self.assertRaisesRegex(Fault, "确认"):
            self.call("devices.bind_adb", target="ADB1")
        for rows in ("ADB1 unauthorized", "ADB1 offline", "ADB1 device\nADB1 device", "OTHER device"):
            self.fake.adb = rows
            self.call("devices.list")
            with self.assertRaisesRegex(Fault, "重新检测"):
                self.call("devices.bind_adb", **params)
        self.fake.adb = "ADB1 device\nOTHER device"
        with self.assertRaisesRegex(Fault, "重新检测"):
            self.call("devices.bind_adb", **params)  # New list since last scan.
        self.assertFalse(self.b.cfg["adb"])
        self.assertTrue(self.b.cfg["agent_propose"])
        self.call("devices.list")
        self.assertEqual(self.call("devices.bind_adb", **params), {"adb": "ADB1"})
        self.assertEqual(json.loads(self.b.file.read_text())["adb"], "ADB1")
        self.assertFalse(self.b.cfg["agent_propose"] or self.b.cfg["expires"])
        with self.assertRaisesRegex(Fault, "已有 ADB"):
            self.call("devices.bind_adb", target="OTHER", confirm="OTHER")
        self.assertEqual(self.b.cfg["adb"], "ADB1")
        self.assertFalse(self.fake.writes or self.b.console)

    def test_failed_write_records_attempt_before_launch(self):
        def fail(args, log=None, **kwargs):
            if log:
                job = self.b.journal.find(self.b.active)
                self.assertEqual(job["attempted"], ["boot"])
                raise Fault("TOOL_FAILED", "模拟工具返回失败")
            return self.fake(args, **kwargs)

        self.b.run = fail
        self.submit(self.plan(reboot=True))
        self.finish()
        job = self.call("job.find", request_id="unique")
        self.assertEqual((job["code"], job["attempted"], job["done"]), ("TOOL_FAILED", ["boot"], []))

    def test_191_safety_and_wait(self):
        self.assertEqual(self.call("doctor")["profile"]["model"], "ESCREEN 1.91‘")
        self.assertEqual(self.call("devices.wait", True, mode="rockusb")["id"], "123")
        for output, code in [("List of rockusb connected(0)", "TIMEOUT"),
                             ("List of rockusb connected(2)", "TARGET_AMBIGUOUS"),
                             (self.fake.ld.replace("123", "321"), "TARGET_MISMATCH")]:
            self.fake.ld = output
            with self.assertRaises(Fault) as error:
                self.call("devices.wait", True, mode="rockusb", timeout=.01)
            self.assertEqual(error.exception.code, code)
        self.fake.ld = FakeTools().ld
        with self.assertRaises(Fault):
            self.b.configure({"agent_parts": ["uboot"], "minutes": 1440})
        self.b.configure(dict(agent_propose=True, minutes=1440))
        sha = self.b.storage.commit(self._temp(b"loader"))["artifact_id"]
        plan = self.plan("rockusb", ["loader"], remote=True, images={"loader": sha})
        self.assertEqual(plan["risks"], ["loader"])
        with self.assertRaisesRegex(Fault, "Web"):
            self.submit(plan, remote=True)
        with self.assertRaisesRegex(Fault, r"ESCREEN 1\.91‘"):
            self.plan("rockusb", ["parameter"], remote=True, images={"parameter": sha})
        with (self.root / "BOOT.img").open("wb") as f:
            f.truncate(12 * 1024**2 + 1)
        with self.assertRaisesRegex(Fault, "容量"):
            self.plan("rockusb")
        self.assertFalse(self.fake.writes)

    def test_target_recheck(self):
        plan = self.plan()
        self.fake.fb = "WRONG\tfastboot\n"
        self.submit(plan)
        self.finish()
        self.assertEqual(self.call("job.find", request_id="unique")["state"], "failed")
        self.assertEqual(self.call("job.find", request_id="unique")["attempted"], [])
        self.assertEqual(self.fake.writes, [])

    def test_bad_partition_and_ambiguous_rockusb(self):
        self.fake.sizes = "FAILED"
        with self.assertRaises(Fault):
            self.plan()
        self.fake.ld = "List of rockusb connected(2)"
        with self.assertRaises(Fault):
            self.plan("rockusb")
        self.assertFalse(self.fake.writes)

    def test_cancel_between_steps(self):
        self.fake.wait = threading.Event()
        job = self.submit(self.plan("rockusb", ["boot", "loader"]))
        self.assertTrue(self.fake.started.wait(2))
        with self.assertRaises(Fault):
            self.call("serial.send", text="x")
        self.call("job.cancel", job=job["job_id"])
        self.fake.wait.set()
        self.finish()
        self.assertEqual(self.fake.writes[0][1], "ul")
        self.assertEqual(self.fake.writes[0][-1 if sys.platform in ("darwin", "linux") else 2], "-noreset")
        self.assertEqual(len(self.fake.writes), 1)
        self.assertEqual(self.call("job.get", job=job["job_id"])["state"], "cancelled")
        self.assertEqual(self.call("job.get", job=job["job_id"])["attempted"], ["loader"])

    def test_simultaneous_retries_start_one_tool(self):
        self.fake.wait = threading.Event()
        plan = self.plan()
        with ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(self.submit, [plan] * 5))
        self.assertEqual(len({r["job_id"] for r in replies}), 1)
        self.assertTrue(self.fake.started.wait(1))
        self.assertEqual(len(self.fake.writes), 1)
        self.fake.wait.set()

    def test_no_late_submission_after_authorization_expires(self):
        self.b.cfg.update(agent_parts=["boot"], expires=time.time() + 30)
        sha = self.b.storage.commit(self._temp(b"boot"))["artifact_id"]
        plan = self.plan(remote=True, images={"boot": sha})
        self.b.cfg["expires"] = time.time() - 1
        with self.assertRaisesRegex(Fault, "失效"):
            self.submit(plan, remote=True)
        self.assertFalse(self.b.pending)
        self.assertFalse(self.fake.writes)

    def test_permission_and_corrupt_snapshot(self):
        sha = self.b.storage.commit(self._temp(b"b"))["artifact_id"]
        self.b.configure(dict(agent_propose=True, minutes=1440))
        p = self.plan(remote=True, images={"boot": sha})
        with self.assertRaisesRegex(Fault, "Web"):
            self.submit(p, remote=True)
        self.b.storage.file(sha).write_bytes(b"changed")
        self.submit(p)
        self.finish()
        self.assertFalse(self.fake.writes)
        self.assertEqual(self.call("job.find", request_id="unique")["code"], "IMAGE_CHANGED")

    def _temp(self, data):
        tmp = self.b.storage.temp()
        tmp.write_bytes(data)
        return tmp

    @unittest.skipIf(os.name == "nt", "POSIX fake adb executable")
    def test_interactive_adb_isolation_and_shutdown(self):
        self.b.tools["adb"] = fake_adb_console(self.root)
        self.addCleanup(self.b.close_console)
        with self.assertRaises(Fault):
            self.call("adb.console.open", True, target="ADB1")
        with self.assertRaises(Fault):
            self.call("adb.console.open", target="OLD")
        token = self.call("adb.console.open", target="ADB1")["token"]
        with self.assertRaises(Fault):
            self.b.dispatch("adb.console.write", dict(board="fixture", token=token, text="x"), session="other")
        with self.assertRaises(Fault):
            self.call("adb.console.read", token="bad")
        self.call("adb.console.write", token=token, text="cd /work\rpwd\r")
        seen = ""
        for _ in range(10):
            seen += self.call("adb.console.read", token=token)["text"]
            if "\r\n/work\r\n" in seen:
                break
        self.assertIn("\r\n/work\r\n", seen)
        self.assertNotIn("/work", str(self.call("events", after=0)))
        process = self.b.console.proc
        self.submit(self.plan("rockusb"))
        self.finish()
        self.assertIsNotNone(process.poll())
        self.assertIsNone(self.b.console)
        self.b.configure({"agent_control": True, "minutes": 1440})
        self.call("adb.console.open", True, target="ADB1")
        self.b.configure({"agent_control": False})
        self.assertIsNone(self.b.console)
        self.call("adb.console.open", target="ADB1")
        self.b.console.deadline = 0
        self.b.prune_console()
        self.assertIsNone(self.b.console)

    def test_adb_and_remote_access(self):
        with self.assertRaises(Fault):
            self.call("adb.shell", remote=True, args=["uname", "-r"])
        with self.assertRaises(Fault):
            self.call("config.set", remote=True, agent_control=True)
        self.b.cfg.update(agent_control=True, expires=time.time()+5)
        self.assertIn("6.1.test", self.call("adb.shell", remote=True, args=["uname", "-r"])["text"])
        self.fake.adb = "ADB1\tunauthorized"
        with self.assertRaisesRegex(Fault, "USB"):
            self.call("adb.shell", args=["uname"])

    def test_lease_takeover_and_cursors(self):
        term = self.b.term
        term.device = object()
        owner = term.acquire("Agent/a")
        with self.assertRaises(Fault):
            term.acquire("本机/b")
        term.acquire("本机/b", force=True)
        with self.assertRaises(Fault):
            term.check("Agent/a", owner)
        self.b.journal.add("serial", "old login:")
        cursor = self.b.journal.cursor()
        with self.assertRaisesRegex(Fault, "匹配"):
            term.expect(cursor, "login:", .02)
        self.b.journal.add("serial", "lo")
        self.b.journal.add("serial", "gin:")
        for _ in range(2):
            self.assertEqual(term.expect(cursor, "login:", .5)["text"], "login:")

    def test_serial_exec(self):
        events = self.b.journal

        class Dev:
            def write(self, raw):
                nonce = re.search(r"([a-f0-9]{16}) ", raw.decode())[1]
                events.add("serial", raw.decode() + "\nok\n__RK" + nonce + ":0\n")
                return len(raw)

        self.b.term.device = Dev()
        r = self.call("serial.exec", args=["echo", "ok"], timeout=1)
        self.assertEqual(r["exit_code"], 0)
        self.assertFalse(self.b.term.state()["owner"])

    def test_keyboard_claims_on_first_key_without_newlines(self):
        output = io.BytesIO()
        self.b.term.device = output
        for text in ("a", "\x1b[A", "\t", "\x7f", "\x03", "\x1b", "中文", "\r"):
            self.call("serial.send", interactive=True, no_eol=True, text=text)
        self.assertEqual(output.getvalue(), "a\x1b[A\t\x7f\x03\x1b中文\r".encode())
        self.assertEqual(self.b.term.state()["owner"], "本机/cli")
        self.assertEqual(self.b.journal.read(kind="input")["events"], [])
        self.b.term.acquire("Agent/second", force=True)
        with self.assertRaisesRegex(Fault, "持有"):
            self.call("serial.send", interactive=True, no_eol=True, text="blocked")
        self.assertNotIn(b"blocked", output.getvalue())

    def test_log_byte_budget_and_gap_survive_restart(self):
        journal = self.b.journal
        start = journal.add("flash", "keep this step", "job-1")
        with patch("boardduet.events.SERIAL_CACHE_BYTES", 1200):
            for _ in range(30):
                journal.add("serial", "串" * 30, raw="x" * 120)
            last = journal.add("serial", "newest")
            self.assertLessEqual(journal.serial_bytes, 1200)
            self.assertEqual(journal.serial_bytes, sum(n for _, n in journal.window))
            with self.assertRaisesRegex(Fault, "轮转"):
                self.b.term.expect(start, "newest", .1)
            journal.db.close()
            self.b = Backend(self.root, self.fake)
        batch = self.b.journal.read(start, "serial")
        self.assertTrue(batch["gap"])
        self.assertEqual(batch["events"][-1]["seq"], last)
        self.assertEqual(self.b.journal.read(job="job-1")["events"][0]["text"], "keep this step")
        self.assertFalse(self.b.journal.read(last, "serial")["gap"])

    def test_slow_tab_only_gets_latest_batch_without_raw(self):
        journal = self.b.journal
        start = journal.cursor()
        with patch("boardduet.events.SERIAL_CACHE_EVENTS", 64):
            for i in range(100):
                journal.add("serial", str(i), raw="YQ==")
        self.assertLessEqual(len(journal.window), 64)
        batch = journal.live(start)
        self.assertTrue(batch["gap"])
        self.assertEqual([e["text"] for e in batch["events"]], [str(n) for n in range(68, 100)])
        self.assertTrue(all(not e["raw"] for e in batch["events"]))
        self.assertEqual(batch["cursor"], journal.cursor())
        journal.add("serial", "next", raw="Yg==")
        self.assertEqual(journal.read(batch["cursor"], "serial")["events"][0]["raw"], "Yg==")
        self.assertFalse(journal.live(batch["cursor"])["gap"])

    def test_expect_retains_bounded_tail_and_split_status(self):
        cursor = self.b.journal.cursor()
        for chunk in ["A" * 50, "B" * 50, "ok\n__R", "Knonce:1", "27\r\n"]:
            self.b.journal.add("serial", chunk)
        with patch("boardduet.serial_port.EXPECT_LIMIT", 72):
            result = self.b.term.expect(cursor, "__RKnonce", 1, marker=True)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["text"], "B" * 50 + "ok\n")
        self.assertEqual(result["exit_code"], 127)

    def test_restart(self):
        self.b.journal.save(dict(job_id="j", request_id="r", state="running"))
        self.b.journal.db.close()
        self.b = Backend(self.root, self.fake)
        self.assertEqual(self.call("job.find", request_id="r")["state"], "unknown")
        self.assertFalse(self.fake.writes)

    def test_remote_approval_preserves_request_id(self):
        self.b.configure(dict(agent_propose=True, minutes=1440))
        sha = self.b.storage.commit(self._temp(b"boot"))["artifact_id"]
        plan = self.plan(remote=True, images={"boot": sha})
        with self.assertRaises(Fault):
            self.submit(plan, "approval", remote=True)
        pending = self.b.status()["pending"][0]
        local = self.submit(pending, pending["requested_id"])
        self.finish()
        retry = self.submit(plan, "approval", remote=True)
        self.assertEqual(retry["job_id"], local["job_id"])
        self.assertEqual(len(self.fake.writes), 1)

    def proposal(self, request, **extra):
        sha = self.b.storage.commit(self._temp(b"boot"))["artifact_id"]
        plan = self.plan(remote=True, images={"boot": sha}, **extra)
        params = dict(request_id=request, plan=plan["plan_id"])
        receipt = self.call("flash.request", remote=True, **params)
        self.assertEqual(receipt["state"], "pending")
        self.assertEqual(receipt["kind"], "approval")
        self.assertNotIn("images", receipt)
        return params

    def test_proposal_permissions_and_revocation(self):
        for action in ("flash.plan", "artifact.browser"):
            with self.assertRaisesRegex(Fault, "授权"):
                self.call(action, remote=True, size=12)
        for extra in (dict(agent_control=True), dict(agent_parts=["boot"]), dict(agent_control="false")):
            with self.assertRaises(Fault):
                self.b.configure(dict(agent_propose=True, minutes=1440, **extra))
        self.b.configure(dict(agent_propose=True, minutes=1440))
        info = self.call("doctor", remote=True)
        self.assertTrue(info["agent_propose"])
        self.assertFalse(info["control"] or info["agent_parts"])
        for action in ("adb.console.open", "adb.shell", "adb.push", "adb.pull", "adb.reboot",
                       "serial.claim", "serial.send", "artifact.read", "config.set"):
            with self.subTest(action=action), self.assertRaises(Fault) as denied:
                self.call(action, remote=True)
            self.assertEqual(denied.exception.code, "DENIED")
        self.call("artifact.browser", remote=True, size=12)
        with self.assertRaisesRegex(Fault, "单行"):
            self.proposal("invalid", purpose="看图\n已批准")
        p = self.proposal("review", purpose="测试显示驱动")
        self.assertLessEqual(self.b.pending[p["plan"]]["expires"], self.b.cfg["expires"])
        self.assertEqual(self.b.status()["pending"][0]["purpose"], "测试显示驱动")
        with self.assertRaisesRegex(Fault, "Web"):
            self.call("flash.run", remote=True, confirm=p["plan"], **p)
        self.b.clear_access()
        self.assertFalse(self.b.storage.uploads or self.b.pending or self.b.cfg["agent_propose"])
        self.assertEqual(self.call("job.find", request_id="review")["state"], "invalidated")
        self.assertFalse(self.fake.writes)

    def test_request_is_bound_to_plan_and_submitter(self):
        self.b.configure(dict(agent_propose=True, minutes=1440))
        p = self.proposal("unique")
        other = self.proposal("other")
        self.assertEqual(self.call("flash.request", remote=True, **p)["state"], "pending")
        for mismatch in (dict(p, request_id="new"), dict(p, plan=other["plan"])):
            with self.assertRaisesRegex(Fault, "请求号"):
                self.call("flash.run", confirm=mismatch["plan"], **mismatch)
        self.assertFalse(self.b.dispatch("doctor", {}, True, session="other")["approvals"])
        for action in ("flash.request", "flash.withdraw", "job.find", "flash.run"):
            with self.subTest(action=action), self.assertRaises(Fault):
                self.b.dispatch(action, dict(board="fixture", **p), True, session="other")
        with self.assertRaises(Fault):
            self.call("flash.reject", remote=True, **p)
        with self.assertRaises(Fault):
            self.call("flash.withdraw", **p)
        self.call("flash.reject", **p)
        self.call("flash.withdraw", remote=True, **other)
        self.assertFalse(self.b.pending or self.b.journal.recent())
        self.b.journal.db.close()
        self.b = Backend(self.root, self.fake)
        for req, state in ((p, "rejected"), (other, "withdrawn")):
            self.assertEqual(self.call("job.find", remote=True, **req)["state"], state)
            with self.assertRaises(Fault):
                self.call("flash.run", confirm=req["plan"], **req)
        with self.assertRaisesRegex(Fault, "请求号"):
            self.submit(self.plan(), "unique")
        self.assertFalse(self.fake.writes)

    def test_expired_and_interrupted_proposals_never_resume(self):
        self.b.configure(dict(agent_propose=True, minutes=1440))
        p = self.proposal("timeout")
        self.call("artifact.browser", remote=True, size=42)
        with patch("time.time", return_value=time.time() + 86401):
            self.assertEqual(self.call("job.find", remote=True, **p)["state"], "expired")
            self.assertFalse(self.b.storage.uploads)
            with self.assertRaises(Fault):
                self.call("flash.run", confirm=p["plan"], **p)
        other = self.proposal("restart")
        self.b.journal.db.close()
        self.b = Backend(self.root, self.fake)
        self.assertEqual(self.call("job.find", remote=True, **other)["state"], "invalidated")
        self.assertFalse(self.b.pending or self.b.journal.recent() or self.fake.writes)

    def test_explicit_request_never_auto_runs_even_with_allowlist(self):
        self.b.configure(dict(agent_parts=["boot"], minutes=1440))
        p = self.proposal("manual", purpose="仅供接板人查看")
        with self.assertRaisesRegex(Fault, "Web"):
            self.call("flash.run", remote=True, **p)
        self.assertFalse(self.fake.writes)
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(lambda _: self.call("flash.run", confirm=p["plan"], **p), range(4)))
        self.finish()
        self.assertEqual(len({job["job_id"] for job in jobs}), 1)
        self.assertFalse(self.b.journal.approvals())
        self.assertEqual(self.call("job.find", remote=True, **p)["state"], "succeeded")
        self.assertNotIn("purpose", self.b.journal.recent()[0])
        self.assertEqual(len(self.fake.writes), 1)

    def test_approval_and_withdrawal_have_a_single_winner(self):
        self.b.configure(dict(agent_propose=True, minutes=1440))
        p = self.proposal("simultaneous")
        start = threading.Barrier(2)

        def decide(withdraw):
            start.wait(timeout=5)
            try:
                if withdraw:
                    return self.call("flash.withdraw", remote=True, **p)
                return self.call("flash.run", confirm=p["plan"], **p)
            except Fault as exc:
                self.assertIn(exc.code, ("NO_REQUEST", "STALE_PLAN"))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(decide, [True, False]))
        self.finish()
        self.assertEqual(sum(bool(x) for x in outcomes), 1)
        final = self.call("job.find", remote=True, **p)
        self.assertEqual(final["state"], "withdrawn" if outcomes[0] else "succeeded")
        self.assertEqual(len(self.fake.writes), int(bool(outcomes[1])))
        self.assertFalse(self.b.pending)

    def test_rebinding_drops_proposal_access_and_invalidates_receipt(self):
        self.b.configure(dict(agent_propose=True, minutes=1440))
        p = self.proposal("rebind")
        self.b.configure(dict(adb="OTHER"))
        self.assertFalse(self.b.cfg["agent_propose"] or self.b.cfg["expires"])
        self.assertEqual(self.call("job.find", remote=True, **p)["state"], "invalidated")
        with self.assertRaises(Fault):
            self.call("flash.run", confirm=p["plan"], **p)
        self.assertFalse(self.fake.writes)

    def test_serial_loopback(self):
        from serial import serial_for_url
        loop = serial_for_url("loop://", timeout=.08)
        port = {"port": "COM-TEST", "hwid": "fake"}
        with patch("boardduet.serial_port.ports", return_value=[port]), patch("serial.Serial", return_value=loop):
            self.b.cfg.update(port)
            self.call("serial.open")
            try:
                start = self.call("serial.send", text="Hello 测试")["cursor"]
                result = self.call("serial.expect", text="Hello 测试", after=start, timeout=2)
                self.assertIn("Hello 测试", result["text"])
                raw = self.call("serial.tail", after=start, raw=True)["events"]
                self.assertIn("Hello".encode(), b"".join(base64.b64decode(e["raw"]) for e in raw))
            finally:
                self.call("serial.close")

    def test_server_cli_json(self):
        with Listener(self.b, 0) as listener:
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            try:
                client_file = self.root / "client.json"
                client_file.write_text(json.dumps({"port": listener.server_port, "token": listener.secret}))
                client_file.chmod(0o600)
                with patch.object(sys, "argv", ["rkctl", "--board", "fixture", "adb", "shell", "--json",
                                                "--", "uname", "-r"]), contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(rkctl_remote.main(client_file), 0)
                self.assertEqual(json.loads(out.getvalue())["result"]["text"], "6.1.test\n")
                with self.assertRaises(ReplyError):
                    Client(dict(port=listener.server_port, token="invalid"), True).call("doctor")
            finally:
                listener.shutdown()

    def test_install_without_ssh(self):
        def local_simulated_ssh(args, **kwargs):
            op = args[-1].rsplit(" ", 1)[-1]
            self.assertIn(op, ("check", "create"))
            script = "import pathlib\npathlib.Path.home=lambda: pathlib.Path.cwd()\n" + pairing.INSTALL
            return run([sys.executable, "-c", script, op], cwd=self.root, **kwargs)

        run = subprocess.run
        def route(args, **kwargs):
            return local_simulated_ssh(args, **kwargs) if args[0] == "ssh" else run(args, **kwargs)

        with patch("subprocess.run", side_effect=route):
            rkctl.install_remote(self.root, argparse.Namespace(port=18766, host="fixture", replace=False))
        self.assertEqual((self.root / ".local/bin/rkctl-remote").read_bytes(),
                         Path(rkctl_remote.__file__).read_bytes())
        self.assertEqual(json.loads((self.root / ".config/rkctl/client.json").read_text())["port"], 18766)

    def test_cli_proposal_round_trip(self):
        profile = self.root / "client.json"
        pairing.pair(self.root, profile, 18766)
        self.b.configure(dict(agent_propose=True, minutes=1440))
        with Listener(self.b, 0, remote=True) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                cfg = json.loads(profile.read_text())
                profile.write_text(json.dumps(dict(cfg, port=server.server_port)))
                def cli(*args):
                    env = dict(os.environ, RKCTL_PROFILE=str(profile), RK_SESSION="reviewer", RK_BOARD="fixture",
                               PYTHONIOENCODING="utf-8")
                    out = subprocess.check_output([sys.executable, rkctl_remote.__file__, *args, "--json"], env=env)
                    return json.loads(out)["result"]

                self.assertTrue(cli("doctor")["agent_propose"])
                plan = cli("flash", "plan", "--mode", "fastboot", "--parts", "boot", "--image",
                           "boot=" + str(self.root / "BOOT.img"), "--purpose", "更新内核")
                self.assertEqual(plan["purpose"], "更新内核")
                params = ("--plan", plan["plan_id"], "--request-id", "manual-1")
                self.assertEqual(cli("flash", "request", *params)["state"], "pending")
                self.assertEqual(cli("job", "find", "--request-id", "manual-1")["plan_id"], plan["plan_id"])
                cli("flash", "withdraw", *params)
                self.assertEqual(cli("job", "find", "--request-id", "manual-1")["state"], "withdrawn")
                self.assertFalse(self.fake.writes or self.b.journal.recent())
            finally:
                server.shutdown()

    def test_real_tls_client_and_upload(self):
        profile = self.root / "client.json"
        pairing.pair(self.root, profile, 18766)
        with Listener(self.b, 0, remote=True) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                cfg = json.loads(profile.read_text("utf-8"))
                cfg["port"] = server.server_port
                c = Client(cfg, board="fixture")
                self.assertEqual(c.call("doctor")["board"], "fixture")
                with self.assertRaises(ReplyError):
                    Client(dict(cfg, pin="0"*64)).call("doctor")
                self.b.cfg.update(agent_control=True, expires=time.time()+30)
                src = self.root / "large.img"
                src.write_bytes(b"X"*550000)
                info = c.upload(src)["result"]
                self.assertEqual(info["artifact_id"], digest(src))
                c.call("adb.push", path="/tmp/data", artifact_id=info["artifact_id"])
                r = c.call("adb.pull", path="/tmp/data")["result"]
                c.download(r, self.root / "copy")
                self.assertEqual((self.root / "copy").read_bytes(), b"device data")
                self.b.cfg["agent_parts"] = ["boot"]
                plan = c.call("flash.plan", mode="fastboot", parts=["boot"],
                              images={"boot": info["artifact_id"]})["result"]
                c.call("flash.run", plan=plan["plan_id"], request_id="build42")
                # A fresh client has only the original request ID, not the job ID.
                self.finish()
                again = Client(cfg, board="fixture")
                result = again.call("job.find", request_id="build42")["result"]
                self.assertEqual(result["state"], "succeeded")
                self.assertEqual(len(self.fake.writes), 1)
                (self.root / "paired.json").unlink()
                with self.assertRaises(ReplyError):
                    c.call("doctor")
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
