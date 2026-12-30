"""A real SFTP subsystem and simulated USB tools; no external service or board."""
import asyncio
import hashlib
import os
import threading
from pathlib import Path
from unittest.mock import patch

import asyncssh

from boardduet.agent_link import Link
from boardduet.core import Fault
from tests.fakes import PARAMETER, FakeTools
from tests.fixtures import SSHFixture, listener
from tests.test_workstation import request


class Firmware(SSHFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.b.run = FakeTools()
        self.b.cfg.update(rockusb="123", fastboot="FB1")
        self.folder = self.home / "rockdev"
        self.folder.mkdir()
        (self.folder / "parameter.txt").write_text(PARAMETER)
        self.boot = self.folder / "boot.img"
        self.boot.write_bytes(b"boot" * 300000)
        (self.folder / "rootfs.img").write_bytes(b"rootfs")
        self.p = dict(board=self.b.cfg["board"], folder="/rockdev", mode="rockusb", parts=["boot"],
                      server=[self.cfg[k] for k in ("host", "port", "fingerprint")])
        self.link.dispatch("link.pair", self.cfg)
        await self.wait("online")

    async def scan(self):
        result = await asyncio.to_thread(self.link.firmware, self.p)
        self.p.update(version=result["version"])
        return result["layout"]

    async def plan(self):
        return await asyncio.to_thread(self.b.firmware_plan, self.link, self.p, "tab")

    def run_plan(self, plan, session="tab", request_id="write"):
        key = plan["plan_id"]
        return self.b.dispatch("flash.run", dict(board=self.p["board"], plan=key, confirm=key,
                                                 request_id=request_id), session=session)

    async def finished(self):
        for _ in range(200):
            if not self.b.active:
                return self.b.journal.recent()[0]["state"]
            await asyncio.sleep(.01)
        self.fail("flash did not finish")

    async def test_browse_sftp_only_lists_one_level_and_does_not_save(self):
        nested = self.folder / "发布 版本"
        nested.mkdir()
        (nested / "child").mkdir()
        (self.folder / "latest").symlink_to(nested.name, target_is_directory=True)

        async def browse(folder):
            return await asyncio.to_thread(self.link.firmware, dict(self.p, folder=folder), browse=True)

        with patch.object(asyncssh.SFTPServer, "read", side_effect=AssertionError("unexpected file read")):
            root = await browse("")
            self.assertEqual(root["path"], "/")
            self.assertIn("rockdev", root["folders"])
            self.assertNotIn("child", root["folders"])
            result = await browse("/rockdev")
            self.assertEqual(result["folders"], ["latest", "发布 版本"])
            self.assertEqual(result["parameter"], "parameter.txt")
            self.assertEqual((await browse("/rockdev/latest"))["folders"], ["child"])
            result = await browse("/rockdev/发布 版本")
            self.assertEqual([item["path"] for item in result["trail"]],
                             ["/", "/rockdev", "/rockdev/发布 版本"])
            for invalid in ("../rockdev", "/rockdev/..", "/rockdev/boot.img", "/missing"):
                with self.assertRaises(Fault):
                    await browse(invalid)
        self.assertNotIn("firmware_dir", self.link.saved)
        self.assertFalse(list(self.b.snapshots.iterdir()))

    async def test_selected_only_frozen_and_consumed(self):
        reads = set()
        read = asyncssh.SFTPServer.read

        def record(server, file, offset, size):
            reads.add(Path(os.fsdecode(file.name)).name)
            return read(server, file, offset, size)

        with patch.object(asyncssh.SFTPServer, "read", record):
            layout = await self.scan()
            self.assertEqual(reads, {"parameter.txt"})
            self.assertTrue(layout["rootfs"]["checked"])
            self.assertFalse(layout["userdata"]["checked"])
            self.assertEqual(Link(self.b).saved["firmware_dir"], "/rockdev")
            self.assertFalse(self.b.cfg["source"])
            plan = await self.plan()
            self.assertEqual(reads, {"parameter.txt", "boot.img"})
        folder = self.b.snapshots / plan["plan_id"]
        original = self.boot.read_bytes()
        sha = hashlib.sha256(original).hexdigest()
        self.assertEqual(plan["images"]["boot"]["artifact_id"], sha)
        self.assertFalse((self.b.storage.root / sha).exists())
        self.boot.write_bytes(b"new build")
        self.assertEqual((folder / "boot").read_bytes(), original)
        with self.assertRaises(Fault):
            self.run_plan(plan, "other")
        self.link.dispatch("link.disconnect", {})
        self.run_plan(plan)
        self.assertEqual(await self.finished(), "succeeded")
        self.assertFalse(folder.exists())
        self.assertEqual(self.b.run.writes[0][-1], str(folder / "boot"))
        with self.assertRaises(Fault):
            self.run_plan(plan, request_id="again")

    async def test_discard_expiry_and_integrity(self):
        self.p.update(mode="fastboot")
        await self.scan()
        plan = await self.plan()
        key = plan["plan_id"]
        self.b.dispatch("flash.discard", dict(board=self.p["board"], plan=key), session="tab")
        self.assertFalse((self.b.snapshots / key).exists())
        plan = await self.plan()
        plan["expires"] = 0
        self.b.prune_plans()
        self.assertFalse(list(self.b.snapshots.iterdir()))
        plan = await self.plan()
        (self.b.snapshots / plan["plan_id"] / "boot").write_bytes(b"corrupt")
        self.run_plan(plan)
        self.assertEqual(await self.finished(), "failed")
        self.assertFalse(list(self.b.snapshots.iterdir()))
        self.assertFalse(self.b.run.writes)

    async def test_changed_or_missing_never_falls_back(self):
        await self.scan()
        self.boot.write_bytes(b"rebuilt")
        with self.assertRaisesRegex(Fault, "重新扫描"):
            await self.plan()
        await self.scan()
        self.p.update(parts=["userdata"], overrides={"userdata": str(self.boot)})
        with self.assertRaisesRegex(Fault, "缺少"):
            await self.plan()
        self.p.update(parts=["erase"])
        with self.assertRaisesRegex(Fault, "不支持"):
            await self.plan()
        self.p.update(parts=["boot"])
        read = asyncssh.SFTPServer.read

        def rebuild(server, file, offset, size):
            data = read(server, file, offset, size)
            if Path(os.fsdecode(file.name)).name == "boot.img":
                self.boot.write_bytes(b"another build")
            return data

        with patch.object(asyncssh.SFTPServer, "read", rebuild), self.assertRaises(Fault):
            await self.plan()
        self.assertFalse(self.b.pending)
        self.assertFalse(list(self.b.snapshots.iterdir()))

    async def test_cancel_during_flash_and_remove_on_config_change(self):
        self.p.update(parts=["parameter", "boot"])
        await self.scan()
        plan = await self.plan()
        self.b.configure(dict(baud=115200))
        self.assertFalse(list(self.b.snapshots.iterdir()))
        plan = await self.plan()
        self.b.run.wait = threading.Event()
        job = self.run_plan(plan)
        self.assertTrue(await asyncio.to_thread(self.b.run.started.wait, 2))
        self.b.dispatch("job.cancel", {"job": job["job_id"]})
        self.b.run.wait.set()
        self.assertEqual(await self.finished(), "cancelled")
        self.assertEqual(len(self.b.run.writes), 1)
        self.assertFalse(list(self.b.snapshots.iterdir()))
        self.assertNotIn("/rockdev", str(self.b.journal.recent()))

    async def test_only_authenticated_management_ui(self):
        code = self.link.dispatch("link.code", {})["code"]
        for action in ("firmware.browse", "flash.browse", "firmware.scan"):
            reply = await asyncio.to_thread(request, self.cfg["web"], action, code, params=self.p)
            self.assertEqual(reply["code"], "DENIED")
        with listener(self.b) as service:
            service.link = self.link
            password = self.ssh.password
            token = await asyncio.to_thread(service.auth.unlock, "127.0.0.1",
                                            dict(password=password, confirm=password, setup=True))
            response = await asyncio.to_thread(request, service.server_port, "firmware.scan", token, params=self.p)
            self.assertTrue(response["ok"], response)
            self.p["version"] = response["result"]["version"]
            self.p["server"][0] = "other"
            with self.assertRaisesRegex(Fault, "更换"):
                await self.plan()
        self.link.dispatch("link.disconnect", {})
        with self.assertRaisesRegex(Fault, "连接"):
            await self.scan()
