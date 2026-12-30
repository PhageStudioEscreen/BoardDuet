"""Station SSH and independent SFTP sources, using real loopback SSH and fake hardware."""
import asyncio
from pathlib import Path
from unittest.mock import patch

from boardduet.core import Fault
from tests.fakes import FakeTools, PARAMETER
from tests.fixtures import SSHFixture


class Sources(SSHFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.b.run = FakeTools()
        self.b.cfg.update(rockusb="123", board="desktop")
        self.server, self.client = self.start_server()
        root = self.home / "images"
        root.mkdir()
        (root / "parameter.txt").write_text(PARAMETER)
        (root / "boot.img").write_bytes(b"kernel"*105000)
        (root / "uboot.img").write_bytes(b"uboot")
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        self.target = self.link.status()["devices"][0]["id"]
        self.p = dict(board="linux", mode="rockusb", parts=["boot"], folder="/images",
                      server=[self.cfg[k] for k in ("host", "port", "fingerprint")])

    async def scan(self, source):
        result = await asyncio.to_thread(source.firmware, self.p)
        self.p["version"] = result["version"]

    async def extra(self, source):
        source.dispatch("sftp.connect", self.cfg)
        self.addAsyncCleanup(asyncio.to_thread, source.close)
        for _ in range(200):
            if source.phase == "online":
                return
            await asyncio.sleep(.02)
        self.fail(source.status())

    async def test_station_ssh_local_and_remote_plans(self):
        await self.scan(self.link)
        self.assertEqual(self.ops, ["ports", "join"])
        self.assertFalse((self.home / ".local/bin/rkctl-remote").exists())
        self.assertEqual(self.link.saved["firmware_dir"], "/images")
        local = await asyncio.to_thread(self.b.firmware_plan, self.link, dict(self.p, board="desktop"), "tab")
        self.assertTrue((self.b.snapshots / local["plan_id"] / "boot").is_file())
        self.b.dispatch("flash.discard", dict(board="desktop", plan=local["plan_id"]), session="tab")
        other = self.server_board
        plan = await asyncio.to_thread(self.link.relay_plan, self.target, self.link, self.p, "tab")
        path = other.snapshots / plan["plan_id"] / "boot"
        self.assertEqual(path.read_bytes(), (self.home / "images/boot.img").read_bytes())
        self.assertEqual(list(self.b.snapshots.iterdir()), [])
        self.assertFalse(list(other.storage.root.iterdir()))
        self.assertFalse(other.storage.uploads)
        run = dict(board="linux", plan=plan["plan_id"], confirm=plan["plan_id"], request_id="demo")
        with self.assertRaises(Fault):
            await asyncio.to_thread(self.link.route, self.target, "flash.run", run, "wrong")
        await asyncio.to_thread(self.link.route, self.target, "flash.run", run, "tab")
        await asyncio.to_thread(other.run.started.wait, 2)
        while other.active:
            await asyncio.sleep(.01)
        self.assertEqual(Path(other.run.writes[0][-1]), path)
        self.assertFalse(path.exists())
        self.assertFalse(self.b.run.writes)

    async def test_independent_ssh_is_not_a_pairing(self):
        await self.scan(self.link)
        saved = self.link.file.read_bytes()
        extra = self.client.sftp
        await self.extra(extra)
        self.assertEqual(self.ops, ["ports", "join"])
        self.assertFalse((self.b.state / "paired.json").exists())
        # Even two connections to the same user/host must not share a scan ticket.
        with self.assertRaisesRegex(Fault, "重新扫描"):
            await asyncio.to_thread(self.link.relay_plan, self.target, extra, self.p, "tab")
        await self.scan(extra)
        self.assertNotIn(self.cfg["password"], extra.file.read_text())
        self.assertEqual(saved, self.link.file.read_bytes())
        self.assertEqual(self.link.phase, "online")
        self.assertFalse(list(self.b.snapshots.iterdir()))
        with patch.object(self.server_board.storage, "commit", side_effect=AssertionError("no cache")):
            plan = await asyncio.to_thread(self.link.relay_plan, self.target, extra, self.p, "tab")
        await asyncio.to_thread(self.link.route, self.target, "flash.discard",
                                dict(board="linux", plan=plan["plan_id"]), "tab")
        self.assertFalse(list(self.server_board.snapshots.iterdir()))
        extra.dispatch("sftp.forget", {})
        self.assertFalse(extra.file.exists())
        self.assertEqual(self.link.phase, "online")

    async def test_shared_risk_still_requires_board_approval(self):
        reverse = self.server.stations
        target = reverse.status()["devices"][0]["id"]
        self.p.update(board="desktop", parts=["uboot"])
        await self.extra(self.server.sftp)
        await self.scan(self.server.sftp)
        plan = await asyncio.to_thread(reverse.relay_plan, target, self.server.sftp, self.p, "tab")
        run = dict(board="desktop", plan=plan["plan_id"], confirm=plan["plan_id"], request_id="risk")
        with self.assertRaises(Fault) as error:
            await asyncio.to_thread(reverse.route, target, "flash.run", run, "tab")
        self.assertEqual(error.exception.code, "APPROVAL_REQUIRED")
        self.assertFalse(self.b.run.writes)
        self.assertEqual(self.b.status()["pending"][0]["requested_id"], "risk")
        self.b.dispatch("flash.run", run)
        await asyncio.to_thread(self.b.run.started.wait, 2)
        while self.b.active:
            await asyncio.sleep(.01)
        self.assertFalse(list(self.b.snapshots.iterdir()))
        self.assertEqual(len(self.b.run.writes), 1)

    async def test_pending_snapshots_survive_preview_close_but_not_rejection_or_withdrawal(self):
        await self.scan(self.link)
        for action in ("flash.reject", "flash.withdraw"):
            plan = await asyncio.to_thread(self.link.relay_plan, self.target, self.link, self.p, "tab")
            key = plan["plan_id"]
            p = dict(board="linux", plan=key, request_id=action)
            snapshot = self.server_board.snapshots / key
            await asyncio.to_thread(self.link.route, self.target, "flash.request", p, "tab")
            for forbidden, session in (("flash.discard", "tab"), ("flash.reject", "tab"), ("flash.withdraw", "other")):
                with self.assertRaises(Fault):
                    await asyncio.to_thread(self.link.route, self.target, forbidden, p, session)
            self.assertTrue(snapshot.is_dir())
            if action == "flash.reject":
                self.server_board.dispatch(action, p)
            else:
                await asyncio.to_thread(self.link.route, self.target, action, p, "tab")
            result = await asyncio.to_thread(self.link.route, self.target, "job.find", p, "tab")
            self.assertEqual(result["state"], "rejected" if action == "flash.reject" else "withdrawn")
            self.assertFalse(snapshot.exists() or self.server_board.pending or self.server_board.run.writes)

    async def test_changed_target_and_failed_upload_leave_no_copies(self):
        await self.scan(self.link)
        storage = self.server_board.storage
        transfer = storage.transfer

        def changed(action, *args, **kwargs):
            result = transfer(action, *args, **kwargs)
            if action == "artifact.chunk":
                self.server_board.run.ld = ""
            return result

        with patch.object(storage, "transfer", side_effect=changed), self.assertRaises(Fault):
            await asyncio.to_thread(self.link.relay_plan, self.target, self.link, self.p, "tab")
        self.assertFalse(storage.uploads)
        self.assertFalse(list(storage.root.iterdir()))
        self.assertFalse(list(self.b.snapshots.iterdir()))
        self.assertFalse(list(self.server_board.snapshots.iterdir()))
        self.assertFalse(self.server_board.pending)
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)

    async def test_reconnect_keeps_folder_and_rejects_other_hosts(self):
        await self.scan(self.link)
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        with self.assertRaisesRegex(Fault, "先连接"):
            await self.scan(self.link)
        self.link.dispatch("station.connect", dict(self.cfg, key=None))
        await self.wait("online")
        self.assertEqual(self.link.source_status()["saved"]["firmware_dir"], "/images")
        self.p["server"][0] = "another-server"
        with self.assertRaisesRegex(Fault, "更换"):
            await self.scan(self.link)
        for action in ("sftp.connect", "firmware.scan", "notices.list", "link.code"):
            with self.assertRaises(Fault, msg=action):
                await asyncio.to_thread(self.link.route, self.target, action, {}, "tab")
