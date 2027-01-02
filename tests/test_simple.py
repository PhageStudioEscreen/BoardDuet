"""Maintenance tests use loopback listeners, private files and synthetic keyboard identities only."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from cryptography.exceptions import InvalidTag
from boardduet import simple_files as files, simple_loader as loader, simple_transport as usb
from boardduet.backend import Backend
from boardduet.core import Fault
from tests.fakes import FakeTools, FakeFiles, FakeDeployment
from tests.fixtures import listener


def fixture(old=False):
    return dict(
        model="PhageStudio EScreen 1.91",
        id="a" * 64,
        sectors=7634944,
        version="" if old else "0.9.3",
        parts=[[label, start, n] for start, n, label in (loader.OLD if old else loader.NEW)]
        + [["userdata", 3186688, 4448223]],
        backups=not old,
        apps=True,
        ota=not old,
    )


class USB(FakeTools):
    def __call__(self, args, **kwargs):
        if args[1:] == ["-d", "get-serialno"]:
            return "ADB1\n"
        return super().__call__(args, **kwargs)


def call(s, op, token="", params=None, headers=None, route="/simple"):
    conn = http.client.HTTPConnection("127.0.0.1", s.server_port, timeout=10)
    try:
        h = {
            "X-RK-UI": "1",
            "X-BoardDuet-Instance": s.instance,
            "Origin": s.launch_url().rstrip("/"),
            "Content-Type": "application/json",
        }
        h.update(headers or {})
        conn.request("POST", route, json.dumps(dict(session=token, op=op, params=params or {})), h)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


class SimpleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.b = Backend(self.home, USB(), file_runner=FakeFiles())
        self.addCleanup(self.b.journal.db.close)
        self.s = self.enterContext(listener(self.b))
        self.info = fixture()
        self.exchange = self.enterContext(patch.object(usb, "exchange", return_value=self.info))
        self.token = call(self.s, "open")[1]["result"]["session"]

    def req(self, op, **params):
        return call(self.s, op, self.token, params)[1]

    def test_isolated_origin_and_authority(self):
        for h in (
            {"Origin": "https://example.invalid"},
            {"X-RK-UI": ""},
            {"X-BoardDuet-Instance": "other"},
            {"Content-Type": "text/plain"},
            {"Authorization": "Bearer " + self.s.secret},
        ):
            self.assertEqual(call(self.s, "open", headers=h)[0], 403)
        self.assertEqual(
            call(
                self.s, "doctor", self.token, route="/v1", headers={"Authorization": "Bearer " + self.token}
            )[0],
            403,
        )
        self.assertTrue(self.s.auth.setup)
        old = self.b.cfg.copy()
        for action in (
            "doctor",
            "serial.open",
            "service.stop",
            "ui.identity",
            "adb.shell",
            "station.connect",
            "config.set",
            "flash",
        ):
            self.assertFalse(self.req(action)["ok"])
        self.assertFalse(self.req("detect", adb="fake")["ok"])
        self.exchange.assert_not_called()
        row = self.req("detect")
        self.assertTrue(row["ok"], row)
        self.assertNotIn("adb", row["result"])
        self.assertTrue(self.s.auth.setup)
        self.assertEqual(self.b.cfg, old)
        self.assertFalse(self.req("history", request=dict(op="boot"))["ok"])

    def test_disconnect_and_layout(self):
        self.b.run.adb = "List of devices attached\n"
        self.assertEqual(self.req("detect")["code"], "NO_DEVICE")
        self.b.run.adb = "List of devices attached\nADB1 device\nother device\n"
        self.assertEqual(self.req("detect")["code"], "USB_REQUIRED")
        self.b.run.adb = "List of devices attached\nADB1 device\n"
        self.info["parts"][-1][1] += 1
        self.assertEqual(self.req("detect")["code"], "LAYOUT")
        self.exchange.return_value = fixture(True)
        self.assertEqual(self.req("detect")["result"]["layout"], "legacy")

    def test_physical_binding_and_consumption(self):
        self.req("detect")
        k = self.req("restart")["result"]["review"]
        with patch("boardduet.simple_system.restart") as restart:
            self.info["id"] = "b" * 64
            self.assertEqual(self.req("confirm", review=k)["code"], "TARGET_CHANGED")
            restart.assert_not_called()
            self.req("detect")
            k = self.req("restart")["result"]["review"]
            restart.return_value = {"verified": "restarting"}
            self.assertTrue(self.req("confirm", review=k)["ok"])
            self.assertFalse(self.req("confirm", review=k)["ok"])
            restart.assert_called_once()

    def test_local_package(self):
        self.req("detect")
        f = self.home / "file.pgsapp"
        f.write_bytes(b"test")
        dep = FakeDeployment()
        dep.pick = "install:" + hashlib.sha256(f.read_bytes()).hexdigest()
        with (
            patch.object(files, "choose", return_value=f),
            patch("boardduet.deployment.exchange", dep),
            patch.object(self.b, "file_runner"),
        ):
            key = self.req("localApp")["result"]["review"]
            self.assertEqual(dep.applied, [])
            self.assertTrue(self.req("cancel", review=key)["ok"])
            self.assertFalse(self.req("confirm", review=key)["ok"])
            self.assertEqual(dep.applied, [])

    def test_previous_stream_accepts_windows_newlines_and_rejects_truncation(self):
        import base64
        import contextlib
        import io
        from types import SimpleNamespace

        payload = zlib.compress(bytes(range(256)) * 100)
        frame = b"BD-PRIOR-2\r\n" + base64.b64encode(payload) + b"\r\n"
        end = b"END " + hashlib.sha256(payload).hexdigest().encode() + b"\r\n"
        for stream, good in [(frame + end, True), (frame, False), (frame + end + b"x", False),
                             (frame + b"END bad\n", False), (b"error\n", False)]:
            child = SimpleNamespace(stdout=io.BytesIO(stream), wait=lambda: 0)
            with patch.object(usb, "_channel", return_value=contextlib.nullcontext(child)):
                if good:
                    self.assertEqual(b"".join(usb.previous(None, None, None, None)), payload)
                else:
                    with self.assertRaises(Fault):
                        list(usb.previous(None, None, None, None))

    def test_release_uses_only_the_reviewed_device_plan_once(self):
        from unittest.mock import Mock

        self.req("detect")
        action = Mock(return_value=dict(cleaned=True))
        def exchange(tool, serial, op, device="", params=None):
            if op == "info":
                return self.info
            self.assertEqual(op, "ota")
            if params == {"op": "storage"}:
                return dict(token="a" * 64, source="0.9.2", reclaim_mib=1580, archivable=True)
            return action(params)
        self.exchange.side_effect = exchange
        self.assertFalse(self.req("releaseSpace", token="a"*64)["ok"])
        plan = self.req("releaseSpace")["result"]
        self.assertNotIn("token", plan["details"])
        self.req("cancel", review=plan["review"])
        self.assertFalse(self.req("confirm", review=plan["review"])["ok"])
        action.assert_not_called()
        plan = self.req("releaseSpace")["result"]
        self.assertTrue(self.req("confirm", review=plan["review"])["ok"])
        self.assertFalse(self.req("confirm", review=plan["review"])["ok"])
        action.assert_called_once_with(dict(op="release", token="a"*64))

    def test_backup_integrity(self):
        p = self.home / "test.bdconfig"
        files.save_file(self.home, p, "config", "device", [b"ab", b"cd"])
        self.assertEqual(b"".join(files.load_file(self.home, p, "config", "device", 8)), b"abcd")
        with self.assertRaises(Fault):
            list(files.load_file(self.home, p, "config", "wrong", 8))
        blob = p.read_bytes()
        for bad in (blob[:-20], blob[:-1] + bytes([blob[-1] ^ 1]), blob + b"x"):
            p.write_bytes(bad)
            with self.assertRaises((Fault, InvalidTag, struct.error)):
                list(files.load_file(self.home, p, "config", "device", 8))

    def test_same_layout_restore(self):
        d = dict(device="a" * 64, layout="compact", sectors=7634944, version="0.9.3")
        p = self.home / "system.bdsystem"
        root = bytearray(8192)
        struct.pack_into("<I", root, 1028, 8)
        root[1080:1082] = b"\x53\xef"
        boot = struct.pack(">II", 0xD00DFEED, 1536).ljust(4096, b"x")
        files.save_file(self.home, p, "system", d, [zlib.compress(boot + root)])
        self.assertEqual(files.original(self.home, p, dict(d, version="0.9.4")), d)
        with self.assertRaises(Fault):
            files.original(self.home, p, dict(d, layout="legacy"))
        with patch.dict(loader.SIZES, compact=(4096, 8192)):
            self.assertEqual(len(loader.unpack_backup(self.b, p, d, self.home)), 512)
        self.assertEqual((self.home / "rootfs.img").read_bytes(), root)

    def test_faulty_signed_ota_cannot_be_replayed_through_the_workbench(self):
        from unittest.mock import Mock
        from boardduet import simple_system as system

        token = "8d5244070d91b7830c362c04510e32198f77cfb96c7eeab23a71df69912d4ce9"
        device = dict(layout="compact", ota=True)
        s = Mock()
        s.call.return_value = dict(phase="verified", token=token, version="0.9.5")
        for op, params in (("status", {}), ("download", dict(token=token)),
                           ("installFirmware", dict(token=token, version="0.9.5"))):
            with self.assertRaises(Fault) as error:
                system.request(s, op, params, device)
            self.assertEqual(error.exception.code, "BLOCKED_FIRMWARE")
        s.call.assert_called_once_with("ota", {"op": "status"})
        s.prepare.assert_not_called()
        s.call.return_value = dict(phase="verified", token="a" * 64, version="0.9.5")
        self.assertEqual(system.request(s, "status", {}, device), s.call.return_value)

    def test_renewed_media_must_match_the_reviewed_receipt(self):
        from types import SimpleNamespace
        from boardduet import simple_system as system

        session = SimpleNamespace(update=lambda text: None)
        plan = {"version": "0.9.5", "sequence": 17}
        with (
            patch.object(files, "choose", return_value=self.home / "copy"),
            patch.object(system, "fetch") as download,
            patch.object(system, "extract", side_effect=Fault("CHANGED", "changed")) as verify,
            patch.object(loader, "snapshot") as backup,
            patch.object(loader, "flash") as flash,
        ):
            with self.assertRaises(Fault):
                system.upgrade(session, {"layout":"legacy"}, None, plan)
            self.assertEqual(download.call_args.args[0], system.BASE + "ota-191-stable/escreen-191-emmc-usb.zip")
            self.assertEqual(verify.call_args.args[-1], plan)
            backup.assert_not_called()
            flash.assert_not_called()

    def test_usb_reset_needs_a_distinct_confirmation(self):
        self.info.update(fixture(True))
        self.req("detect")
        with (
            patch("boardduet.simple_system.fetch"),
            patch(
                "boardduet.simple_system.verify_manifest",
                return_value={"version": "0.9.5", "wipe_userdata": True},
            ),
            patch("boardduet.simple_system.upgrade", return_value={"verified": "booted"}) as apply,
        ):

            def prepare():
                response = self.req("check")["result"]
                self.assertTrue(response["details"]["wipe_userdata"])
                return response["review"]

            old = prepare()
            self.assertFalse(self.req("confirm", review=old)["ok"])
            self.assertFalse(self.req("confirmUsbErase", review=old)["ok"])
            cancelled = prepare()
            self.assertTrue(self.req("cancel", review=cancelled)["ok"])
            self.assertFalse(self.req("confirmUsbErase", review=cancelled)["ok"])
            apply.assert_not_called()
            good = prepare()
            self.assertTrue(self.req("confirmUsbErase", review=good)["ok"])
            self.assertFalse(self.req("confirmUsbErase", review=good)["ok"])
            apply.assert_called_once()

            expired = prepare()
            apply.side_effect = Fault("RESULT_UNKNOWN", "timeout")
            self.assertEqual(self.req("confirmUsbErase", review=expired)["code"], "RESULT_UNKNOWN")
            self.assertEqual(self.req("check")["code"], "NO_DEVICE")
            self.info.update(fixture())
            self.assertEqual(self.req("detect")["result"]["layout"], "compact")
            self.assertFalse(self.req("confirmUsbErase", review=expired)["ok"])
            self.assertEqual(apply.call_count, 2)

    def test_reboot_wait_only_confirms_matching_device_layout_and_version(self):
        d = dict(device="a" * 64, adb="ADB1", layout="legacy", version="")
        target = dict(layout="compact", version="0.9.5")
        ready = dict(d, **target)
        offline = Fault("NO_DEVICE", "offline")
        progress = []
        with patch.object(loader, "time") as clock, patch.object(usb, "detect") as detect:
            clock.monotonic.side_effect = [100, 100, 102, 104, 106]
            detect.side_effect = [offline, dict(ready, layout="legacy"), dict(ready, version="0.9.4"), ready]
            result = loader.reboot_wait(self.b, d, target, progress.append)
            self.assertEqual(result, {"verified": "booted", "version": "0.9.5"})
            self.assertIn("6 秒", progress[-1])
            clock.monotonic.side_effect = [100, 100, 460]
            detect.side_effect = [offline]
            with self.assertRaises(Fault) as exc:
                loader.reboot_wait(self.b, d, target, progress.append)
            self.assertEqual(exc.exception.code, "RESULT_UNKNOWN")
            clock.monotonic.side_effect = [100, 100]
            detect.side_effect = [dict(ready, device="b" * 64)]
            with self.assertRaises(Fault) as exc:
                loader.reboot_wait(self.b, d, target, progress.append)
            self.assertEqual(exc.exception.code, "TARGET_CHANGED")

    def test_gpt_retains_userdata_extent_not_contents(self):
        data = fixture(True)
        a = bytearray(16384)
        for i, (name, start, size) in enumerate(data["parts"]):
            offset = i * 128
            a[offset : offset + 32] = os.urandom(32)
            struct.pack_into("<QQ", a, offset + 32, start, start + size - 1)
            b = name.encode("utf-16le")
            a[offset + 56 : offset + 56 + len(b)] = b

        def head(first, last, entries):
            h = bytearray(512)
            struct.pack_into("<8sIIIIQQQQ", h, 0, b"EFI PART", 65536, 92, 0, 0, first, last, 34, 7634910)
            struct.pack_into("<QIII", h, 72, entries, 128, 128, zlib.crc32(a))
            struct.pack_into("<I", h, 16, zlib.crc32(h[:92]))
            return h

        primary = bytes(510) + b"\x55\xaa" + head(1, 7634943, 2) + a
        tail = bytes(a + head(7634943, 1, 7634911))
        new, backup = loader.tables(primary, tail, 7634944)
        self.assertEqual(new[1024 + 640 : 1024 + 768], a[384:512])
        self.assertEqual(backup[:16384], new[1024:])
        with self.assertRaises(Fault):
            loader.tables(primary, bytes(len(tail)), 7634944)

    def test_streaming_backup_restore(self):
        from types import SimpleNamespace

        data = dict(device="a" * 64, layout="legacy", adb="ADB1", version="0.9.1", sectors=7634944)
        s = SimpleNamespace(board=self.b, probe=lambda: None, update=lambda msg: None)
        source = self.home / "save.bdsystem"
        boot = struct.pack(">II", 0xD00DFEED, 1536).ljust(4096, b"x")
        root = bytearray(os.urandom(2 << 20))
        root[1080:1082] = b"\x53\xef"
        struct.pack_into("<I", root, 1028, 2048)
        struct.pack_into("<I", root, 1048, 0)

        def chunks(board, d, args, length):
            blob = boot if length == 4096 else root
            for pos in range(0, length, 262144):
                yield blob[pos : pos + 262144]

        with (
            patch.dict(loader.SIZES, legacy=(len(boot), len(root))),
            patch.object(loader, "stream", chunks),
        ):
            self.assertEqual(loader.snapshot(s, data, source)["verified"], "saved")
            loader.unpack_backup(self.b, source, data, self.home)
            self.assertEqual((self.home / "rootfs.img").read_bytes(), root)
        with self.assertRaises(Fault):
            files.original(self.home, source, dict(data, device="different"))

        from boardduet import simple_system
        prior = self.home / "previous.bdsystem"
        packed = zlib.compress(boot + root)
        frames = [packed[i:i+files.CHUNK] for i in range(0, len(packed), files.CHUNK)]
        plan = dict(source="0.9.2", token="b"*64, hashes=dict(
            boot=hashlib.sha256(boot).hexdigest(), rootfs="0"*64))
        with (patch.dict(loader.SIZES, compact=(len(boot), len(root))),
              patch.object(files, "choose", return_value=prior),
              patch.object(usb, "previous", return_value=frames)):
            device = dict(data, layout="compact")
            with self.assertRaises(Fault):
                simple_system.archive_previous(s, device, plan)
            self.assertFalse(prior.exists())
            plan["hashes"]["rootfs"] = hashlib.sha256(root).hexdigest()
            self.assertEqual(simple_system.archive_previous(s, device, plan)["verified"], "archived")
            self.assertEqual(files.original(self.home, prior, device)["version"], "0.9.2")
            with self.assertRaises(FileExistsError):
                simple_system.archive_previous(s, device, plan)

    def test_loader_handoff_is_bound_and_fail_closed(self):
        from types import SimpleNamespace

        d = dict(device="a" * 64, layout="legacy", adb="ADB1", version="0.9.1", sectors=7634944)
        target = dict(layout="compact", version="0.9.4")
        session = SimpleNamespace(board=self.b, probe=lambda: None, update=lambda msg: None)
        migration = dict(version=target["version"], wipe_userdata=True, images={})
        for part in ("rootfs", "uboot", "recovery", "boot", "userdata"):
            data = part.encode().ljust(4096, b"x")
            (self.home / (part + ".img")).write_bytes(data)
            migration["images"][part] = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        (self.home / "boardduet.json").write_text("{}")
        first = bytes(34 * 512)
        last = bytes(33 * 512)
        reads = {0: first, 8192: bytes(4 * 1024 * 1024)}
        writes = []
        online = False

        def runner(args, **kwargs):
            nonlocal online
            if "reboot" in args:
                online = True
            if args[1] == "rd":
                online = False
            if args[1] == "rl":
                Path(args[4]).write_bytes(reads[int(args[2], 16)])
            if args[1] == "wl":
                index, n = int(args[2], 16), int(args[3], 16)
                self.assertTrue(
                    index + n <= 3186688 or (index == 7634911 and n == 33) or (index == 3186688 and n == 8)
                )
                writes.append(index)
                reads[index] = Path(args[4]).read_bytes()
                self.assertEqual(len(reads[index]), n * 512)
            return ""

        def devices(mode, **kw):
            return [] if not online else [dict(id="usb", mode="loader")]

        with (
            patch.object(self.b, "run", runner),
            patch.object(self.b, "enumerate", devices),
            patch.object(self.b.loader, "_wait_loader", return_value="usb"),
            patch.object(loader, "stream", return_value=[last]) as read_tail,
            patch.object(loader, "usb_read", side_effect=lambda b, d, k, n: bytes(n)),
            patch.object(loader, "tables", return_value=(first, last)),
            patch.object(loader, "verify_images", return_value=bytes(512)),
            patch.object(loader, "check_ext4"),
            patch("boardduet.simple_system.verify_manifest", return_value=migration),
            patch.object(loader, "reboot_wait", return_value=target),
        ):
            loader.flash(session, d, self.home, target, migration=migration)
            # adb exec-out quotes argv itself. Extra quotes make sh look for
            # an executable whose name is the whole dd command.
            read_tail.assert_called_once_with(
                self.b,
                d,
                ["sh", "-c", "dd if=/dev/mmcblk0 bs=512 skip=7634911 count=33 2>/dev/null"],
                len(last),
            )
            self.assertEqual(writes, [3162112, 2899968, 81920, 16384, 8192, 3186688, 7634911, 0])
            self.assertEqual(reads[3186688], (self.home / "userdata.img").read_bytes())
            self.assertEqual(reads[3162112][16384:16397], b"boot-recovery")
            self.assertEqual(reads[3162112][1 << 20 : (1 << 20) + 512], bytes(512))
            writes.clear()
            with self.assertRaises(Fault):
                loader.flash(session, d, self.home, target)
            self.assertEqual(writes, [])
            template = self.home / "userdata.img"
            original = template.read_bytes()
            template.write_bytes(bytes(len(original)))
            with self.assertRaises(Fault):
                loader.flash(session, d, self.home, target, migration=migration)
            self.assertFalse(online)
            self.assertEqual(writes, [])
            template.write_bytes(original)
            reads[8192] = bytes(4 * 1024 * 1024)
            loader.flash(session, d, self.home, d)
            self.assertEqual(writes, [40960, 16384])
            writes.clear()
            reads[0] = b"wrong"
            with self.assertRaises(Fault):
                loader.flash(session, d, self.home, target, migration=migration)
            self.assertEqual(writes, [])

    def test_real_review_binding_and_signed_receipt(self):
        self.req("detect")
        catalog = dict(app="clock", source="demo", version="0.1.3", publisher="f" * 64, sha256="e" * 64)
        requests = []

        def exchange(tool, serial, op, device="", params=None):
            if op == "info":
                return self.info
            if op=="network":return {}
            requests.append(op)
            if op == "offer":
                return dict(
                    **catalog,
                    id="clock",
                    installed="0.9.0-dev",
                    state_token="c" * 64,
                    risks=["unofficial"],
                    backup_only=True,
                )
            self.assertEqual(op, "apply")
            self.assertEqual(params["state_token"], "c" * 64)
            raise Fault("PLAN_CHANGED", "changed")

        self.exchange.side_effect = exchange
        first = self.req("install", **catalog)["result"]
        self.assertTrue(first["details"]["backup_only"])
        self.assertNotIn("state_token", first["details"])
        second = self.req("install", **catalog)["result"]
        self.assertFalse(self.req("confirm", review=first["review"])["ok"])
        self.assertEqual(self.req("confirm", review=second["review"])["code"], "PLAN_CHANGED")
        self.assertFalse(self.req("confirm", review=second["review"])["ok"])
        self.assertEqual(requests, ["offer", "offer", "apply"])

    def test_legacy_preferences_and_stale_guard(self):
        from boardduet import simple_device

        root = self.home / "pgs"
        (root / "system").mkdir(parents=True, mode=0o700)
        root.chmod(0o700)
        file = root / "system/settings.json"
        before = b'{"schema_version":1,"revision":1}'
        file.write_bytes(before)
        with (
            patch.object(simple_device, "BASE", root),
            patch("os.path.ismount", return_value=True),
            patch("os.access", return_value=False),
            patch("os.sync"),
        ):
            real_stat = Path.lstat

            def info(p):
                stat = real_stat(p)
                return __import__("types").SimpleNamespace(
                    st_mode=stat.st_mode,
                    st_uid=0,
                    st_dev=stat.st_dev,
                    st_nlink=stat.st_nlink,
                    st_size=stat.st_size,
                )

            real_path = Path.stat

            def attributes(p, *a, **kw):
                if str(p) == "/userdata":
                    return real_path(root)
                return real_path(p, *a, **kw)

            with patch.object(Path, "lstat", info), patch.object(Path, "stat", attributes):
                payload = simple_device.legacy_config("legacy.export", {})
                preview = simple_device.legacy_config("legacy.preview", payload)
                file.write_bytes(b'{"schema_version":1,"revision":2}')
                with self.assertRaisesRegex(simple_device.Refused, "CHANGED"):
                    simple_device.legacy_config("legacy.import", dict(payload, token=preview["token"]))
                new = simple_device.legacy_config("legacy.preview", payload)
                simple_device.legacy_config("legacy.import", dict(payload, token=new["token"]))
                self.assertEqual(file.read_bytes(), before)

    def test_clock_is_confirmed_and_uses_host_time(self):
        ops=[]
        def exchange(tool,serial,op,device="",params=None):
            if op=="info":return self.info
            if op=="network":return {"epoch":100,"route":False}
            ops.append(params)
            return {"verified":"clock"}
        self.exchange.side_effect=exchange
        data=self.req("detect")["result"]
        self.assertTrue(data["network"]["clock_missing"])
        self.assertFalse(self.req("syncClock",epoch=1800000000)["ok"])
        k=self.req("syncClock")["result"]["review"]
        self.assertFalse(ops)
        with patch("time.time",return_value=1800000000):
            self.assertEqual(self.req("confirm",review=k)["result"]["verified"],"clock")
        self.assertEqual(ops,[{"epoch":1800000000}])
