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
from tests.fixtures import SSHFixture, enroll, listener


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
                    user=self.link.status()["program_link"]["user"], scope=scope, minutes=1440)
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
    async def test_remote_sdk_plan_is_bound_to_ssh_connection(self):
        from boardduet import dev_sources
        from tests.catalog_fixture import catalog
        from tests.test_managed_sdk import release
        dev = self.desktop.development
        with patch.object(dev_sources,"fetch",return_value=json.dumps(dict(catalog(),full=release())).encode()):
            row = await asyncio.to_thread(dev.request,dict(op="sdkPlan",scope="full",mode="remote",
                                            connection=self.connection,folder=str(self.home)))
        self.assertEqual(row["root"],str(self.home/"BoardDuet-RK3506"))
        self.assertFalse((self.home/"BoardDuet-RK3506").exists())
        if "token" not in row:
            self.assertTrue(row["missing"] or not row["compatible"])
            return
        self.ssh.conn.abort()
        await self.wait("retrying")
        await self.wait("online")
        with self.assertRaises(Fault):
            await asyncio.to_thread(dev.request,dict(op="sdkApply",confirm=True,token=row["token"]))
        self.assertIsNone(dev.assets.status())
        self.assertFalse((self.home/"BoardDuet-RK3506").exists())

    async def test_recover_checkout_only_on_same_account_and_directory(self):
        folder = self.home/"my project"
        project_fixture(folder)
        row = await self.grant("full", minutes=0)
        old = await self.web("attach", grant=row["id"], target=row["target"], folder=str(folder))
        remembered, = (await self.web("list"))["targets"][0]["grants"][0]["projects"]
        self.assertRegex(remembered["entry"], "^[a-f0-9]{32}$")
        pointer = self.home/".cache/boardduet"/remembered["entry"]/"run.py"
        self.assertTrue(pointer.is_file())
        self.assertNotIn(str(folder), json.dumps(await self.web("list")))

        async def reconnect():
            self.ssh.conn.abort()
            await self.wait("retrying")
            await self.wait("online")
            self.connection = self.link.status()["program_link"]["connection"]
            return (await self.web("list"))["targets"][0]["grants"][0]

        first = await reconnect()
        self.assertTrue(first["restored"])
        self.assertNotEqual(first["id"], row["id"])
        runner, = first["projects"]
        self.assertTrue(runner["remembered"])
        self.assertNotEqual(runner["id"], old["project"])
        self.assertEqual(runner["entry"], remembered["entry"])
        for cwd in (self.home, folder):
            proc = await asyncio.create_subprocess_exec(sys.executable, "-I", "-B", str(pointer),
                "hardware", "doctor", "--json", cwd=cwd, stdout=-1, stderr=-1)
            out, err = await asyncio.wait_for(proc.communicate(), 6)
            if cwd == self.home:
                self.assertNotEqual(proc.returncode, 0)
            else:
                self.assertEqual(proc.returncode, 0, err)
                self.assertEqual(json.loads(out)["program_id"], first["id"])
        self.assertFalse((folder/"calls").exists())
        p = dict(grant=first["id"], target=first["target"], project=runner["id"])
        self.assertEqual((await self.web("check", **p))["code"], "OK")
        web = self.link.direct.routes[first["id"]][0]
        web.projects[runner["id"]].close()
        web.prune()
        await asyncio.to_thread(self.link.direct.run, self.link.direct.restore_checkout, first["id"])
        new, = (await self.web("list"))["targets"][0]["grants"][0]["projects"]
        self.assertNotEqual(new["id"], runner["id"])
        with self.assertRaises(Fault):
            await self.web("forget", **p)
        folder.rename(self.home/"old")
        project_fixture(folder)
        changed = await reconnect()
        self.assertEqual(changed["restore_error"], "PROJECT_CHANGED")
        self.assertFalse(changed["projects"] or (folder/"calls").exists())
        self.assertFalse(pointer.exists())
        await self.web("forget", grant=changed["id"], target=changed["target"], project="")
        after = await reconnect()
        self.assertNotIn("restore_error", after)
        self.assertFalse(after["projects"])
        self.assertTrue(after["restored"])
        self.manage("revoke", after)
        self.assertFalse(self.b.programs.saved.rows)

    async def test_preview_control_matches_grant_and_never_accepts_remote_paths(self):
        from boardduet.simulator import attached, feedback
        project_fixture(self.home)
        for scope in ("read", "ask", "full"):
            row = await self.grant(scope)
            args = dict(grant=row["id"], target=row["target"])
            pid = (await self.web("attach", **args, folder=str(self.home)))["project"]
            client = ProgramClient(row["handle"], row["board"])
            def send(**fields):
                return client.call("preview.set", **dict(dict(mode="simulator", app="demo", project=pid), **fields))
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(send, app="../demo")
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(send, project="0"*24)
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(send, folder="/tmp")
            if scope == "read":
                with self.assertRaises(ReplyError):
                    await asyncio.to_thread(send)
                self.manage("revoke", row)
                continue
            _, project = await asyncio.to_thread(attached, self.desktop, self.link.direct, row["id"], pid)
            self.assertEqual(project.sim_folder, str(self.home))
            event = (await asyncio.to_thread(send))["result"]
            report = dict(board=row["board"], grant=row["id"], id=event["id"], state="running")
            feedback(self.b, report)
            status = await asyncio.to_thread(client.call,"doctor")
            self.assertEqual(status["result"]["program"]["preview"]["state"], "running")
            ready = (await asyncio.to_thread(send, mode="ready", app=""))["result"]
            with self.assertRaises(Fault):
                feedback(self.b, report)
            report.update(id=ready["id"], state="chime")
            with patch("boardduet.simulator.screen_chime") as play:
                if scope == "ask":
                    with self.assertRaises(Fault):
                        feedback(self.b, report)
                    report["confirm"] = True
                feedback(self.b, report)
                with self.assertRaises(Fault):
                    feedback(self.b, report)
                play.assert_called_once()
            self.manage("revoke", row)
        self.assertFalse(self.b.run.writes)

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
        for op in ("pgs.signing", "pgs.forget", "ui.development", "ui.app.info", "ui.app.save", "ui.app.build"):
            with self.assertRaises(ReplyError) as denied:
                await asyncio.to_thread(client.call, op, compiler="connected", connection=self.connection, **p)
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
            self.assertNotIn(row["id"], self.b.programs.grants)
            self.assertFalse(self.b.programs.command_summary())
            adb.assert_not_called()
        with self.assertRaises(Fault):
            await self.web("list")

    async def test_remembered_mode_reconnect_uses_new_credentials_and_no_pending_work(self):
        row = await self.grant("full", minutes=0, approve=False)
        self.assertIsNone(row["expires"])
        self.assertFalse(self.b.programs.saved.rows)
        self.manage("approve_ask", row)
        original = self.b.programs.grants[row["id"]]
        raw = self.b.programs.saved.path.read_text()
        self.assertNotIn(row["id"], raw)
        self.assertNotIn(original["ticket"], raw)
        old = ProgramClient(row["handle"], "desk")
        await asyncio.to_thread(old.call, "screen.request", request_id="pending")
        self.ssh.conn.abort()
        await self.wait("retrying")
        await self.wait_clean(row)
        await self.wait("online")
        fresh, = self.b.programs.summary()
        self.assertTrue(fresh["restored"])
        self.assertEqual(fresh["status"], "active")
        self.assertEqual(fresh["scope"], "ask")
        self.assertNotIn("screen", fresh)
        self.assertNotEqual(fresh["handle"], row["handle"])
        self.assertNotEqual(fresh["target"], row["target"])
        self.assertNotEqual(self.b.programs.grants[fresh["id"]]["ticket"], original["ticket"])
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(old.call, "doctor")
        current = ProgramClient(fresh["handle"], "desk")
        self.assertFalse((await asyncio.to_thread(current.call, "doctor"))["result"]["control"])
        self.manage("revoke", fresh)
        await self.wait_clean(fresh)
        self.assertFalse(self.b.programs.saved.rows or self.b.run.writes)

    async def test_disconnect_revoke_offline_and_forget(self):
        row = await self.grant("read", minutes=1440)
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        await self.wait_clean(row)
        remembered, = self.b.programs.offline()
        self.assertNotIn("handle", remembered)
        self.assertNotIn("issuer", remembered)
        self.manage("revoke", remembered)
        self.link.dispatch("station.connect", dict(self.cfg, direct=True))
        await self.wait("online")
        self.assertFalse(self.b.programs.grants)
        self.connection = self.link.status()["program_link"]["connection"]
        await self.grant("read", minutes=1440)
        self.link.dispatch("station.forget", {})
        await self.wait("idle")
        self.assertFalse(self.b.programs.saved.rows)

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
        self.assertFalse(self.link.status()["devices"])
        self.assertNotIn(live["id"], self.b.programs.grants)
        self.assertTrue(all(g["info"]["restored"] for g in self.b.programs.grants.values()))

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

    async def test_build_progress_is_scoped_and_cannot_claim_device_success(self):
        row = await self.grant("read")
        client = ProgramClient(row["handle"], row["board"], "pgs")
        folder = program_socket(row["handle"]).parent
        (self.home/"tools").mkdir(exist_ok=True)
        (self.home/"tools/escreen").write_text("""import sys
assert sys.argv[1:] == ['dev-package',sys.argv[2],'--out','output','--json']
sys.exit(0 if sys.argv[2]=='focus' else 1)
""")
        for app, expected in (("focus", "packaged"), ("broken", "failed")):
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", str(folder/"run.py"), "build", app, "--out", "output",
                cwd=self.home, stdout=-1, stderr=-1)
            out, err = await asyncio.wait_for(child.communicate(), 10)
            self.assertEqual(child.returncode, int(app == "broken"), (out, err))
            grant, = self.b.programs.summary()
            self.assertEqual(grant["build"]["state"], expected)
            self.assertEqual(grant["build"]["app"], app)
            self.assertNotIn("deployment", grant)
        for change in (dict(state="installed"), dict(app="../focus", state="running"), dict(state="packaged")):
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(client.call, "build.progress", **dict({"app": "focus", "job": "a"*32}, **change))
        self.manage("revoke", row)
        await self.wait_clean(row)
        self.assertFalse(self.b.programs.summary() or self.b.run.writes)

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
