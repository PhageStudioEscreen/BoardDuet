"""Real SSH and Linux program client, without creating any Linux workstation."""
import asyncio
import json
import os
import sys
import unittest
from unittest.mock import patch

from boardduet.core import Fault
from rkctl_remote import ProgramClient, ReplyError, program_socket
from tests.fakes import FakeDeployment, FakeFiles, FakeTools, fake_frame, project_fixture
from tests.fixtures import SSHFixture, listener
from tests.test_programs import enroll


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "Linux non-root SSH login")
class DirectFixture(SSHFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.b.run, self.b.file_runner = FakeTools(), FakeFiles()
        self.b.cfg.update(board="desk", adb="ADB1")
        self.desktop = self.enterContext(listener(self.b))
        self.link = self.desktop.stations
        await asyncio.to_thread(enroll, self.desktop)
        self.enable_direct()
        self.link.dispatch("station.connect", dict(self.cfg, direct=True))
        await self.wait("online")
        status = self.link.status()
        self.assertEqual(self.ops, ["direct"])
        self.assertFalse(status["devices"] or status["program_targets"] or self.link.sessions)
        self.assertTrue(status["program_link"]["direct"])
        self.connection = status["program_link"]["connection"]

    async def asyncTearDown(self):
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")

    async def grant(self, scope="read", approve=True, **changes):
        data = dict(board="desk", connection=self.connection,
                    user=self.link.status()["program_link"]["user"], scope=scope, minutes=5)
        row = await asyncio.to_thread(self.link.request_connected, dict(data, **changes))
        self.assertNotIn("ticket", row)
        if approve:
            self.manage("approve", row)
        return row

    def manage(self, action, row):
        self.b.programs.manage("program."+action, dict(board="desk", id=row["id"]))

    async def web(self, action, **extra):
        p = dict(compiler="connected", connection=self.connection, board="desk")
        return await asyncio.to_thread(self.link.compiler, "pgs."+action, dict(p, **extra), False)

    async def wait_clean(self, row):
        for _ in range(100):
            if not program_socket(row["handle"]).parent.exists():
                return
            await asyncio.sleep(.03)
        self.fail("Temporary client still present")


class SingleDesktop(DirectFixture):
    async def test_serial_loopback_and_private_cursor(self):
        from serial import serial_for_url
        port = dict(port="test-uart", hwid="sample")
        self.b.cfg.update(port)
        self.b.journal.add("serial", "private history")
        row = await self.grant("full")
        client = ProgramClient(row["handle"], "desk")
        async def run(op, **p):
            return (await asyncio.to_thread(client.call, "serial."+op, **p))["result"]
        with patch("boardduet.serial_port.ports", return_value=[port]), \
                patch("serial.Serial", return_value=serial_for_url("loop://", timeout=.04)):
            await run("open")
            try:
                await run("send", text="serial-直连")
                for _ in range(50):
                    result = await run("tail", after=0)
                    if "serial-直连" in result["text"]:
                        break
                    await asyncio.sleep(.03)
                self.assertIn("serial-直连", result["text"])
                self.assertNotIn("private history", result["text"])
            finally:
                await run("close")

    async def test_project_attachment_requires_local_web_and_current_connection(self):
        from rkctl_remote import Client
        project_fixture(self.home)
        row = await self.grant(approve=False)
        p = dict(grant=row["id"], target=row["target"], folder=str(self.home))
        with self.assertRaises(Fault):
            await self.web("attach", **p)
        self.manage("approve", row)
        client = Client(dict(port=self.desktop.server_port, token=self.desktop.secret), True, "desk")
        with self.assertRaises(ReplyError) as denied:
            await asyncio.to_thread(client.call, "pgs.attach", compiler="connected", connection=self.connection, **p)
        self.assertEqual(denied.exception.response["code"], "DENIED")
        for changes in ({"target": "local"}, {"connection": "stale"}, {"folder": "/tmp/../etc"}, {"argv": []}):
            with self.assertRaises(Fault):
                await self.web("attach", **dict(p, **changes))
        self.assertFalse((self.home/"calls").exists())

    async def test_no_forward_no_credentials_no_fallback(self):
        self.ssh.direct = False
        with self.assertRaises(Fault) as failure:
            await self.grant("full")
        self.assertEqual(failure.exception.code, "BAD_FORWARD")
        self.assertFalse(self.b.programs.grants or self.link.sessions)
        self.assertEqual(self.link.status()["phase"], "online")
        self.assertTrue(self.link.status()["program_link"]["message"])
        self.assertFalse((self.home/".config/rkctl/client.json").exists())
        self.assertFalse((self.home/".local/bin/rkctl-remote").exists())
        with self.assertRaises(Fault):
            await self.grant("full", connection="old")
        self.ssh.direct = True
        row = await self.grant("read")
        self.assertEqual(row["scope"], "read")
        self.assertFalse(self.link.status()["program_link"]["message"])
        self.assertEqual(self.ops, ["direct"])

    async def test_invalid_device_reply_does_not_end_ssh_or_leak_diagnostics(self):
        row = await self.grant()
        client = ProgramClient(row["handle"], "desk")
        with patch.object(self.b, "discover", side_effect=RuntimeError("PRIVATE")):
            with self.assertRaises(ReplyError) as denied:
                await asyncio.to_thread(client.call, "devices.list")
        self.assertEqual(denied.exception.response["code"], "OPERATION_FAILED")
        self.assertNotIn("PRIVATE", str(denied.exception.response))
        self.assertEqual((await asyncio.to_thread(client.call, "doctor"))["station"], row["target"])

    async def test_lost_ssh_and_pending_decision_do_not_survive_reconnect(self):
        row = await self.grant("ask")
        client = ProgramClient(row["handle"], "desk")
        with patch.object(self.b, "adb") as adb:
            task = asyncio.create_task(asyncio.to_thread(client.call, "adb.version"))
            for _ in range(100):
                if self.b.programs.command_summary():
                    break
                await asyncio.sleep(.025)
            review, = self.b.programs.command_summary()
            self.ssh.conn.abort()
            with self.assertRaises((OSError, ValueError, ReplyError)):
                await asyncio.wait_for(task, 5)
            await self.wait_clean(row)
            for _ in range(180):
                link = self.link.status()["program_link"]
                if link and link["connection"] != self.connection:
                    break
                await asyncio.sleep(.04)
            self.assertTrue(link and link["connection"] != self.connection)
            with self.assertRaises(Fault):
                self.manage("approve_command", review)
            self.assertFalse(self.b.programs.grants)
            adb.assert_not_called()
        with self.assertRaises(Fault):
            await self.web("list")

    async def test_parallel_sessions_are_isolated_and_expire(self):
        first, second = await asyncio.gather(self.grant("read"), self.grant("full"))
        read, control = [ProgramClient(row["handle"], "desk") for row in (first, second)]
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(read.call, "adb.version")
        self.assertTrue((await asyncio.to_thread(control.call, "doctor"))["result"]["control"])
        with self.b.gate:
            self.b.programs.grants[second["id"]]["until"] = 0
        await self.wait_clean(second)
        self.assertEqual((await asyncio.to_thread(read.call, "doctor"))["program_id"], first["id"])
        self.assertFalse(self.b.run.writes)

    async def test_private_route_identity_revocation_and_reconnect(self):
        with self.assertRaises(Fault):
            await self.grant(user="other")
        row = await self.grant(approve=False)
        client = ProgramClient(row["handle"], "desk")
        self.assertEqual((client.path.parent.stat().st_mode & 0o777), 0o700)
        with self.assertRaises(ReplyError) as denied:
            await asyncio.to_thread(client.call, "doctor")
        self.assertEqual(denied.exception.response["code"], "PENDING_APPROVAL")
        self.manage("approve", row)
        status = await asyncio.to_thread(client.call, "doctor")
        self.assertEqual(status["station"], row["target"])
        self.assertEqual(status["result"]["program"]["scope"], "read")
        for op in ("config.get", "program.approve", "adb.version", "adb.shell", "station.list", "transfer.request"):
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(client.call, op)
        self.manage("revoke", row)
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(client.call, "doctor")
        await self.wait_clean(row)
        live = await self.grant()
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        self.assertFalse(self.b.programs.grants)
        await self.wait_clean(live)
        self.link.dispatch("station.connect", dict(self.cfg, direct=True))
        await self.wait("online")
        with self.assertRaises(Fault):
            await self.web("list")
        self.assertFalse(self.link.status()["devices"] or self.b.programs.grants)

    async def test_web_status_screenshot_and_deployment(self):
        folder = self.home/"existing project"
        project_fixture(folder)
        row = await self.grant("full")
        request = dict(grant=row["id"], target=row["target"])
        with self.assertRaises(Fault):
            await self.web("attach", **request, folder=str(self.home))
        result = await self.web("attach", **request, folder=str(folder))
        request.update(result)
        info = (await self.web("list"))["targets"][0]["grants"][0]
        self.assertEqual(info["projects"][0]["id"], request["project"])
        self.assertTrue(info["direct"])
        self.assertFalse((folder/"calls").exists())
        status = await self.web("check", **request)
        self.assertEqual(status["code"], "OK")
        self.assertTrue(status["screen"] and status["deploy"])
        shot = dict(request, request_id="3"*32, policy="full")
        with patch("boardduet.screen.read_frame", side_effect=fake_frame):
            self.assertEqual((await self.web("screen", **shot, step="request"))["state"], "approved")
            capture = await self.web("screen", **shot, step="capture")
            self.assertEqual(capture["screenshot"]["recipient"], "keyboard")
        deployment = FakeDeployment()
        with patch("boardduet.deployment.exchange", side_effect=deployment):
            receipt = await self.web("deploy", **request, step="list", request_id="4"*32, policy="full")
            pick = receipt["deployment"]["items"][0]["pick"]
            args = dict(request, step="submit", pick=pick, request_id="5"*32, policy="full")
            await self.web("deploy", **args)
            for _ in range(100):
                if not self.b.programs.worker:
                    break
                await asyncio.sleep(.025)
            self.assertEqual((await self.web("deploy", **args))["deployment"]["state"], "succeeded")
            self.assertEqual(len(deployment.applied), 1)
        self.manage("revoke", row)
        await self.wait_clean(row)

    async def test_single_entry_for_hardware_and_rebind(self):
        row = await self.grant("ask")
        entry = program_socket(row["handle"]).parent/"run.py"
        async def hardware(*args):
            child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-B", str(entry), "hardware",
                    "--json", *args, cwd=self.home, stdout=-1, stderr=-1, env={"PATH": os.defpath})
            data, err = await asyncio.wait_for(child.communicate(), 8)
            self.assertFalse(err)
            return json.loads(data)
        self.assertEqual((await hardware("doctor"))["station"], row["target"])
        self.assertTrue((await hardware("notify", "--text", "test"))["ok"])
        task = asyncio.create_task(hardware("adb", "shell", "--", "uname", "-r"))
        for _ in range(120):
            if self.b.programs.command_summary() or task.done():
                break
            await asyncio.sleep(.025)
        review, = self.b.programs.command_summary()
        self.manage("approve_command", review)
        self.assertEqual((await task)["result"]["text"], "6.1.test\n")
        self.b.configure(dict(adb="another"))
        await self.wait_clean(row)
        self.assertFalse(self.b.programs.grants or self.b.run.writes)
