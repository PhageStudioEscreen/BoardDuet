"""A Linux workstation may broker scoped requests without acquiring a device route."""
import asyncio
import json
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import asyncssh

from boardduet.core import ROOT, Fault
from boardduet.stations import Stations
from rkctl_remote import Client, ProgramClient, ReplyError
from tests.fakes import FakeFiles, FakeTools
from tests.fixtures import SSHFixture, enroll
from tests.test_station_cli import cli


@unittest.skipUnless(sys.platform == "linux", "Linux program broker")
class ProgramChannel(SSHFixture):
    async def connect(self, share=False):
        self.server, self.desktop = self.start_server()
        self.b.run = FakeTools()
        self.b.cfg.update(adb="ADB1", agent_control=True, expires=time.time()+3600)
        self.alias = self.b.cfg["board"]
        self.server_board.cfg.update(board=self.alias, adb="NOT-THIS-BOARD")
        self.manager = Client(dict(port=self.desktop.server_port, token=self.desktop.secret), True, self.alias)
        self.compiler = Client(dict(port=self.server.server_port, token=self.server.secret), True, self.alias)
        await asyncio.to_thread(enroll, self.server)
        await asyncio.to_thread(enroll, self.desktop)
        self.link.dispatch("station.connect", dict(self.cfg, share=share))
        await self.wait("online")

    def channel(self):
        return self.link.status()["program_link"]

    async def toggle(self, enabled, connection=None):
        return (await asyncio.to_thread(self.manager.call, "station.program", enabled=enabled,
                                        connection=connection or self.channel()["connection"]))["result"]

    async def apply(self, scope="read"):
        return (await asyncio.to_thread(self.manager.call, "program.request_connected", user="builder",
                                        minutes=1440, scope=scope, connection=self.channel()["connection"]))["result"]

    def account(self):
        # The ordinary suite runs under a single unprivileged UID. In a
        # two-account integration environment, run the client as builder.
        if os.geteuid() == 0:
            self.enterContext(patch("boardduet.program_bridge.peer_uid", return_value=20001))
        return patch("boardduet.program_bridge.program_uid", return_value=os.geteuid() or 20001)

    async def agent(self, *args, expected=0):
        return await asyncio.to_thread(cli, self.home, *args, expected=expected, remote=True)

    async def test_reviewer_returns_decision_to_requesting_workstation(self):
        from tests.test_workstation import request
        await self.connect()
        await self.toggle(True)
        broker = self.server.stations.program_bridge
        token = enroll(self.desktop)
        remote = enroll(self.server)
        with self.account():
            for action, expected in (("reject", "rejected"), ("approve_ask", "active")):
                row = await self.apply("full")
                self.assertEqual(broker.decision(row["id"])["status"], "pending")
                decision = await asyncio.to_thread(request, self.desktop.server_port, "program."+action, token,
                                                   params=dict(board=self.alias, id=row["id"]))
                self.assertTrue(decision["ok"], decision)
                for _ in range(100):
                    result = broker.decision(row["id"])
                    if result["status"] != "pending":
                        break
                    await asyncio.sleep(.05)
                self.assertEqual(result["status"], expected)
                returned = await asyncio.to_thread(request, self.server.server_port, "program.decision", remote,
                                                   params=dict(board=self.alias, id=row["id"]))
                self.assertEqual(returned["result"], result)
                if expected == "active":
                    self.assertEqual(result["scope"], "ask")
                    with self.assertRaises(ReplyError):
                        await asyncio.to_thread(self.manager.call, "program.reject", id=row["id"])
                    self.assertEqual(self.b.programs.summary()[0]["status"], "active")

    async def test_reuse_and_end_to_end(self):
        await self.connect()
        client, profile = self.home / ".local/bin/rkctl-remote", self.home / ".config/rkctl/client.json"
        for path in (client, profile):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"earlier independent pairing")
        self.assertEqual(self.channel()["mode"], "off")
        self.assertFalse(self.server.stations.status()["program_targets"])
        conn = self.link.connection
        before = self.link.file.read_bytes()
        enabled = await self.toggle(True)
        self.assertEqual(enabled["program_link"]["mode"], "program")
        self.assertIs(self.link.connection, conn)
        self.assertEqual(self.ops, ["join", "ports"])
        self.assertEqual(before, self.link.file.read_bytes())
        self.assertFalse(self.link.saved["share"])
        self.assertFalse(self.server.stations.status()["devices"])
        targets = await asyncio.to_thread(cli, self.server_board.state, "program", "targets")
        local, target = targets["result"]["targets"]
        self.assertEqual(local["id"], "local")
        self.assertTrue(target["id"].startswith("program-"))
        self.assertNotIn("token", str(targets))
        self.assertNotIn("token", str(enabled))
        self.assertEqual((await asyncio.to_thread(cli, self.server_board.state, "station", "list"))
                         ["result"]["stations"], [dict(local, kind="local")])
        with self.assertRaises(Fault):
            self.server.stations.peer(target["id"])
        self.b.journal.add("serial", "not for this account")
        with self.account():
            self.assertTrue((await self.agent("capabilities"))["result"]["notify"])
            request = await self.apply("version")
            self.assertEqual(request["target"], target["id"])
            self.assertNotIn("ticket", str(request))
            args = ("--program", request["handle"], "--board", self.alias)
            self.assertEqual((await self.agent(*args, "doctor", expected=2))["code"], "PENDING_APPROVAL")
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(self.compiler.call, "program.approve", id=request["id"])
            await asyncio.to_thread(self.manager.call, "program.approve", id=request["id"])
            response = await self.agent(*args, "doctor")
            self.assertEqual(response["station"], target["id"])
            self.assertEqual(response["program_id"], request["id"])
            self.assertEqual(response["session"], "station-test")
            self.assertEqual(self.b.programs.summary()[0]["target"], target["id"])
            status = response["result"]
            self.assertEqual(status["system"], sys.platform)
            self.assertEqual(status["workspace"]["adb"], "ADB1")
            self.assertTrue(status["can_notify"])
            self.assertIn("notify", status["capabilities"])
            self.assertFalse(status["control"])
            self.b.journal.add("serial", "desktop serial")
            self.server_board.journal.add("serial", "compiler serial")
            self.assertEqual((await self.agent(*args, "serial", "tail"))["result"]["text"], "desktop serial")
            self.assertEqual((await self.agent(*args, "adb", "version"))["result"]["text"], "6.1.test\n")
            self.assertEqual((await self.agent(*args, "adb", "version", expected=2))["code"], "ALREADY_USED")
            self.assertEqual((await self.agent(*args, "adb", "shell", "--", "uname", "-r", expected=2))
                             ["code"], "DENIED")
            picture = ROOT / "docs/images/agent-notices.png"
            receipt = await self.agent(*args, "notify", "--title", "示意图", "--text", "不是审批", "--image", str(picture))
            message, = self.b.notices.messages()
            self.assertEqual(message["id"], receipt["result"]["id"])
            self.assertEqual(message["program"], request["id"])
            self.assertEqual(message["text"], "不是审批")
            self.assertEqual(self.b.notices.image(message["id"])[0], picture.read_bytes())
            self.assertFalse(self.b.journal.approvals() or self.server_board.notices.messages())
            self.assertTrue(self.b.programs.summary()[0]["verified"])
            self.assertTrue(self.b.programs.summary()[0]["notified"])
            await self.toggle(False)
            self.assertFalse(self.b.programs.grants)
            self.assertFalse(self.server.stations.status()["program_targets"])
            self.assertEqual(self.link.phase, "online")
            self.assertIs(self.link.connection, conn)
            params = dict(folder="/", server=[self.cfg[k] for k in ("host", "port", "fingerprint")])
            folders = await asyncio.to_thread(self.link.firmware, params, browse=True)
            self.assertIn("workstation", folders["folders"])
            self.assertIn((await self.agent(*args, "doctor", expected=2))["code"], ("STATION_OFFLINE", "GRANT_EXPIRED"))
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)
        for path in (client, profile):
            self.assertEqual(path.read_bytes(), b"earlier independent pairing")
        self.assertFalse(self.b.state.joinpath("paired.json").exists())

    async def test_no_ordinary_rpc_or_cross_station_authority(self):
        await self.connect()
        await self.toggle(True)
        channel = next(iter(self.server.stations.sessions.values()))["program"]
        peer = Client(channel, board=self.alias)
        for action in ("doctor", "peer.live", "peer.ping", "peer.leave", "notify", "notices.list",
                       "adb.shell", "serial.tail", "config.get", "config.set", "station.program", "link.code",
                       "peer.program_request", "peer.program_offer", "program.approve", "program.list", "program.targets",
                       "program.request", "program.request_connected", "flash.run", "job.list", "artifact.begin"):
            with self.subTest(action=action), self.assertRaises(ReplyError) as error:
                await asyncio.to_thread(peer.call, action, args=["uname"], text="no")
            self.assertEqual(error.exception.response["code"], "DENIED")
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(peer.call, "program.invoke", id="forged", ticket="forged")
        trusted = Client(self.link.outgoing["peer"], board=self.alias)
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(trusted.call, "peer.program_offer", channel=dict(channel, pin="0"*64))
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(trusted.call, "peer.program_request", user="builder", target="local",
                                    minutes=1440, scope="read")
        self.assertFalse(self.b.notices.messages() or self.server_board.programs.grants)
        with self.account():
            target = self.server.stations.status()["program_targets"][0]
            result = (await asyncio.to_thread(cli, self.server_board.state, "program", "request", "--user", "builder",
                                              "--station", target["id"], "--board", self.alias, "--scope", "read"))["result"]
            self.manager.call("program.approve", id=result["id"])
            program = ProgramClient(result["handle"], self.alias)
            for action in ("notices.clear", "notices.list", "notices.image", "program.approve", "adb.version"):
                with self.assertRaises(ReplyError):
                    await asyncio.to_thread(program.call, action)
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(program.call, "notify", text="hello", program="forged", command="approve")
            self.assertFalse(self.b.notices.messages())
            await self.toggle(False)
            await self.toggle(True)
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(program.call, "doctor")
            # The old port was closed. Even reusing the credential on the
            # live TLS listener cannot reach the freshly opened channel.
            old = Client(dict(channel, port=self.link.listener.server_port))
            with self.assertRaises(ReplyError) as error:
                await asyncio.to_thread(old.call, "program.probe")
            self.assertEqual(error.exception.response["code"], "UNAUTHORIZED")

    async def test_disconnect_and_stale_window_never_restore_authority(self):
        await self.connect()
        await self.toggle(True)
        with self.account():
            grant = await self.apply()
        stale = self.channel()["connection"]
        self.ssh.conn.abort()
        await self.wait("retrying")
        self.assertFalse(self.b.programs.grants)
        await self.wait("online")
        self.assertEqual(self.channel()["mode"], "off")
        self.assertFalse(self.server.stations.status()["program_targets"])
        with self.assertRaises(ReplyError) as error:
            await self.toggle(True, stale)
        self.assertEqual(error.exception.response["code"], "SOURCE_CHANGED")
        self.assertFalse(self.b.programs.grants)
        with self.assertRaises(ReplyError):
            self.manager.call("program.approve", id=grant["id"])

    async def test_reopen_verified_program_channel_rechecks_uid_and_original_deadline(self):
        await self.connect()
        await self.toggle(True)
        with self.account():
            grant = (await asyncio.to_thread(self.manager.call, "program.request_connected",
                                            user="builder", scope="read", minutes=10080,
                                            connection=self.channel()["connection"]))["result"]
            self.manager.call("program.approve", id=grant["id"])
            await self.toggle(False)
        self.assertFalse(self.b.programs.grants)
        with patch("boardduet.program_bridge.program_uid", return_value=20002):
            await self.toggle(True)
            self.assertFalse(self.b.programs.grants)
            await self.toggle(False)
        with self.account():
            await self.toggle(True)
            fresh, = self.b.programs.summary()
            self.assertTrue(fresh["restored"])
            self.assertEqual(fresh["expires"], grant["expires"])
            self.assertNotEqual(fresh["id"], grant["id"])
            self.assertEqual(fresh["status"], "active")
            self.assertFalse(self.link.saved["share"])

    async def test_follow_only_reads_after_approval_and_stops_with_channel(self):
        await self.connect()
        await self.toggle(True)
        with self.account():
            grant = await self.apply()
            self.b.journal.add("serial", "before")
            self.manager.call("program.approve", id=grant["id"])
            self.b.journal.add("serial", "after")
            process = await asyncio.create_subprocess_exec(
                sys.executable, ROOT/"rkctl_remote.py", "--program", grant["handle"], "--board", self.alias,
                "serial", "tail", "--follow", "--jsonl", "--timeout", "10", stdout=-1, stderr=-1)
            try:
                first = json.loads(await asyncio.wait_for(process.stdout.readline(), 5))
                self.assertEqual(first["result"]["text"], "after")
                await self.toggle(False)
                out, _ = await asyncio.wait_for(process.communicate(), 5)
                self.assertEqual(process.returncode, 2)
                self.assertIn(json.loads(out)["code"], ("GRANT_EXPIRED", "STATION_OFFLINE"))
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

    async def test_late_heartbeat_cannot_restore_expired_shared_authority(self):
        # Simulate a delayed heartbeat landing before the periodic prune tick.
        stations = Stations(self.b, None)
        self.addCleanup(stations.close)
        stations.outgoing = dict(peer={}, connection="first", shared_token="share")
        entry = dict(until=time.monotonic()+30, role="shared", tag="old")
        stations.sessions["share"] = entry
        grant = self.b.programs.open(dict(user="builder", uid=20001, board=self.b.cfg["board"],
                                          minutes=1440, scope="read"), "build", entry)
        entry["until"] = 0
        conn = Mock(wait_closed=AsyncMock(), is_closed=Mock(return_value=True))
        with patch.object(stations, "_ping", return_value={"board": "test"}), \
                patch("asyncio.wait", side_effect=[(set(), set()), ({1}, set())]):
            with self.assertRaises(ConnectionError):
                await stations._monitor(conn)
        self.assertNotIn("share", stations.sessions)
        self.assertNotIn(grant["info"]["id"], self.b.programs.grants)

    async def test_lost_program_lease_does_not_restore_or_end_ssh(self):
        await self.connect()
        await self.toggle(True)
        with self.account():
            await self.apply()
        conn = self.link.connection
        remote = self.server.stations
        with remote.lock:
            entry, = remote.sessions.values()
            entry["program_until"] = 0
        self.assertFalse(remote.status()["program_targets"])
        for _ in range(120):
            if self.channel()["mode"] == "off":
                break
            await asyncio.sleep(.05)
        self.assertEqual(self.channel()["mode"], "off")
        self.assertTrue(self.channel()["message"])
        self.assertFalse(self.b.programs.grants)
        self.assertIs(self.link.connection, conn)
        self.assertEqual(self.link.phase, "online")
        self.assertFalse(self.link.saved["share"])

    async def test_legacy_server_or_forward_failure_preserves_workstation(self):
        # Both ends run in this process: simulate a legacy reply without a capability.
        original = Stations._ping
        async def old_ping(link, peer):
            data = await original(link, peer)
            data.pop("program_version", None)
            return data
        with patch.object(Stations, "_ping", old_ping):
            await self.connect()
        self.assertEqual(self.channel()["mode"], "unsupported")
        with self.assertRaises(ReplyError) as error:
            await self.toggle(True)
        self.assertEqual(error.exception.response["code"], "UPGRADE_REQUIRED")
        self.assertEqual(self.ops, ["join"])
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        self.link.dispatch("station.connect", self.cfg)
        await self.wait("online")
        with patch.object(self.link.connection, "forward_remote_port", side_effect=OSError("port in use")):
            with self.assertRaises(ReplyError) as error:
                await self.toggle(True)
        self.assertEqual(error.exception.response["code"], "BAD_FORWARD")
        self.assertEqual(self.channel()["mode"], "off")
        self.assertFalse(self.server.stations.status()["program_targets"] or self.link.sessions)
        self.assertEqual(self.link.phase, "online")
        self.assertTrue((await self.toggle(True))["program_link"])

    async def test_existing_explicit_share_does_not_need_another_forward(self):
        await self.connect(share=True)
        self.assertEqual(self.channel()["mode"], "shared")
        with self.assertRaises(ReplyError):
            await self.toggle(True)
        with self.account():
            result = await self.apply()
        self.assertTrue(result["target"].startswith("shared-"))
        self.assertEqual(self.ops, ["ports", "join"])
        self.assertEqual(self.b.programs.summary()[0]["status"], "pending")
        self.assertFalse(self.server.stations.status()["program_targets"])

    async def test_program_files_use_original_reverse_channel_and_clean_on_disconnect(self):
        await self.connect()
        await self.toggle(True)
        self.b.file_runner = files = FakeFiles()
        self.server_board.file_runner = wrong = FakeFiles()
        with self.account():
            grant = await self.apply("files")
            self.manager.call("program.approve", id=grant["id"])
            args = ("--program", grant["handle"], "--board", self.alias)
            dest = self.home/"received.bin"
            pull = (*args, "adb", "pull", "/tmp/boardduet/frame.bin", str(dest), "--request-id", "pull-1")
            waiting = asyncio.create_task(self.agent(*pull, "--timeout", "10"))
            for _ in range(100):
                item = self.b.programs.summary()[0].get("file")
                if item:
                    break
                await asyncio.sleep(.05)
            self.assertEqual(item["state"], "pending")
            self.assertFalse(files.calls or dest.exists())
            approval = dict(id=grant["id"], job=item["job_id"], request_id="pull-1")
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(self.compiler.call, "program.approve_file", **approval)
            self.manager.call("program.approve_file", **approval)
            result = (await waiting)["result"]
            self.assertEqual(result["state"], "succeeded")
            self.assertEqual(dest.read_bytes(), files.data)
            push = (*args, "adb", "push", str(dest), "/tmp/boardduet/new.bin", "--request-id", "push-1")
            row = (await self.agent(*push, "--submit-only"))["result"]
            self.assertEqual(row["sha256"], result["sha256"])
            self.manager.call("program.approve_file", id=grant["id"], job=row["job_id"], request_id="push-1")
            self.assertEqual((await self.agent(*push))["result"]["state"], "succeeded")
            self.assertEqual(files.written, [files.data])
            self.assertFalse(wrong.calls)
            # A partial export must not get served by the compile host when
            # the channel goes down, even if its configured alias is identical.
            client = ProgramClient(grant["handle"], self.alias, "station-test")
            row = (await asyncio.to_thread(client.call, "transfer.request", request_id="partial",
                                         path="/tmp/boardduet/frame.bin", direction="pull", limit=2000000))["result"]
            key = dict(job=row["job_id"], request_id="partial")
            self.manager.call("program.approve_file", id=grant["id"], **key)
            await asyncio.to_thread(client.call, "adb.pull", **key)
            worker = self.b.programs.worker
            if worker:
                await asyncio.to_thread(worker.join, 3)
            await asyncio.to_thread(client.call, "transfer.read", **key, offset=0)
            self.assertTrue(list(self.b.storage.exchange.iterdir()))
            await self.toggle(False)
            self.assertFalse(list(self.b.storage.exchange.iterdir()))
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(client.call, "transfer.read", **key, offset=524288)
            self.assertFalse(wrong.calls)
            self.assertFalse(self.server.stations.status()["devices"])
            self.assertEqual(self.ops, ["join", "ports"])

    async def test_changed_ssh_identity_does_not_replace_the_saved_server(self):
        await self.connect()
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        saved = self.link.file.read_bytes()
        key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
        self.link.dispatch("station.connect", dict(self.cfg, key=key))
        await self.wait("error")
        self.assertIn("指纹", self.link.message)
        self.assertEqual(self.link.file.read_bytes(), saved)
        self.assertIsNone(self.channel())
        self.assertEqual(self.ops, ["join"])
