"""Manager -> registered project -> same restricted grant. No real devices or credentials."""
import asyncio
import json
import os
import sys
import unittest
from unittest.mock import patch

from boardduet.core import Fault
from rkctl_remote import Client, ProgramClient, ReplyError
from tests.fakes import FakeDeployment, FakeTools, fake_frame, project_fixture
from tests.fixtures import SSHFixture, enroll
from tests.test_station_cli import cli
from tests.test_workstation import request


@unittest.skipUnless(sys.platform == "linux", "Linux broker and worker")
class WebProjects(SSHFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.server, self.desktop = self.start_server()
        self.b.run = FakeTools()
        self.alias = self.b.cfg["board"]
        self.b.cfg.update(adb="ADB1")
        self.server_board.cfg.update(board=self.alias, adb="")
        self.server_board.run.adb = ""
        self.manager = Client(dict(port=self.desktop.server_port, token=self.desktop.secret), True, self.alias)
        self.tokens = {service: enroll(service) for service in (self.desktop, self.server)}
        self.link.dispatch("station.connect", self.cfg)
        await self.wait("online")
        connection = self.link.status()["program_link"]["connection"]
        await asyncio.to_thread(self.manager.call, "station.program", enabled=True, connection=connection)
        self.connection = self.link.status()["program_link"]["connection"]
        self.enterContext(patch("boardduet.program_bridge.program_uid", return_value=os.geteuid() or 20001))
        if not os.geteuid():
            self.enterContext(patch("boardduet.program_bridge.peer_uid", return_value=20001))
        self.folder = self.home/"private project"
        self.cli = project_fixture(self.folder)

    async def grant(self, local=False, approve=True, scope="version"):
        if local:
            caller = Client(dict(port=self.server.server_port, token=self.server.secret), True, self.alias)
            reply = caller.call("program.request", user="builder", target="local", scope=scope)
        else:
            caller = self.manager
            reply = await asyncio.to_thread(caller.call, "program.request_connected", user="builder", minutes=1440,
                                            scope=scope, connection=self.connection)
        info = reply["result"]
        if approve:
            caller.call("program.approve", id=info["id"])
        return info

    async def web(self, service, action="list", **params):
        local = service is self.server
        data = dict(board=self.alias, compiler="local" if local else "connected",
                    connection="" if local else self.connection)
        data.update(params)
        return await asyncio.to_thread(request, service.server_port, "pgs."+action, self.tokens[service], params=data)

    async def attach(self, grant, name="Lab"):
        child, message = await self.start_project(self.folder, grant, name)
        return child, dict(target=grant["target"], grant=grant["id"], project=message["result"]["id"])

    async def test_local_preview_uses_existing_worker_without_reselecting_path(self):
        from boardduet import simulator
        row = await self.grant(local=True, scope="ask")
        for name in ("sim/tools/xfocus.c", "apps/demo/CMakeLists.txt"):
            file = self.folder/name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        (self.folder/"apps/demo/base").mkdir()
        (self.folder/"apps/demo/base/info.json").write_text('{"id":"demo","name":{"zh-cn":"demo"}}')
        worker, check = await self.attach(row)
        web, project = simulator.attached(self.server, None, row["id"], check["project"])
        self.assertIsNone(project.sim_folder)
        self.assertTrue(project.local_sim)
        with simulator.channel(None, project) as channel:
            channel.settimeout(4)
            channel.sendall(b'{"folder":"/not/the/project","app":""}\n')
            self.assertEqual(json.loads(channel.recv(4096))["apps"], {"demo":"demo"})
        self.assertTrue(project.connected())
        self.assertIsNone(worker.returncode)
        self.assertEqual(web.info["target"], "local")
        self.assertFalse((self.folder/"calls").exists())

    async def test_app_list_is_project_scoped_read_only_and_independent_of_preview(self):
        row = await self.grant(local=True, scope="full")
        worker, check = await self.attach(row)
        app_root = self.folder/"apps"
        (app_root/"demo/base").mkdir(parents=True)
        (app_root/"demo/base/info.json").write_text('{"id":"demo","name":{"zh-cn":"本机示例"},"version":"2.0.1","author":"Dev"}')
        (app_root/"draft").mkdir()
        (app_root/"broken/base").mkdir(parents=True)
        (app_root/"broken/base/info.json").write_text("invalid")
        (app_root/"alias").symlink_to(app_root/"demo")
        (app_root/"icon.png").write_text("not an app")
        (app_root/"file").touch()
        (app_root/".hidden").mkdir()
        (self.folder/"Makefile").write_text("sim:\n\ttouch executed\n")
        params=dict(board=self.alias, connection="", grant=row["id"], project=check["project"])
        def listing(**changes):
            return request(self.server.server_port,"ui.apps",self.tokens[self.server],params=dict(params,**changes))
        with self.server.sim_lock:
            reply=await asyncio.to_thread(listing)
            self.assertTrue(reply["ok"],reply)
            self.assertEqual(reply["result"]["apps"],{"demo":"本机示例","draft":"draft","broken":"broken"})
            self.assertEqual(set(reply["result"]["reserved"]),{"file","alias"})
            self.assertEqual(reply["result"]["metadata"], {"demo":{"version":"2.0.1","author":"Dev"}})
            self.assertEqual(reply["result"]["runnable"], [])
        self.assertNotIn(str(self.folder), str(reply))
        self.assertFalse((self.folder/"executed").exists() or (self.folder/"calls").exists())
        for bad in (dict(project="0"*24), dict(folder="/tmp"), dict(grant="0"*32), dict(board="other")):
            self.assertFalse((await asyncio.to_thread(listing, **bad))["ok"])
        self.assertIsNone(worker.returncode)
        self.server_board.programs.manage("program.revoke",dict(board=self.alias,id=row["id"]))
        self.assertFalse((await asyncio.to_thread(listing))["ok"])

    async def test_same_grant_from_both_workstations_no_implicit_device_access(self):
        g = await self.grant()
        worker, check = await self.attach(g)
        self.assertFalse((self.folder/"calls").exists())
        for manager in (self.server, self.desktop):
            catalog = (await self.web(manager))["result"]
            row = next(r for r in catalog["targets"] if r["id"] == g["target"])
            self.assertEqual(row["grants"][0]["projects"], [dict(id=check["project"], name="Lab")])
            self.assertNotIn("ticket", str(catalog))
            self.assertNotIn(str(self.folder), str(catalog))
            reply = await self.web(manager, "check", **check)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(reply["result"]["code"], "OK")
            self.assertEqual(reply["result"]["sdk"], "OK")
            self.assertNotIn("PRIVATE", str(reply))
        self.assertFalse(self.b.programs.summary()[0].get("used"))
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)
        self.assertEqual(self.ops, ["join", "ports"])
        self.assertEqual((self.folder/"calls").read_text().splitlines(),
                         ["capabilities --json","doctor --device","device status"]*2)
        self.b.run.adb = ""
        result = (await self.web(self.desktop, "check", **check))["result"]
        self.assertEqual(result["code"], "ADB_OFFLINE")
        self.manager.call("program.revoke", id=g["id"])
        self.assertFalse((await self.web(self.desktop, "check", **check))["ok"])
        await asyncio.wait_for(worker.wait(), 6)

    async def test_local_linux_ignores_missing_sdk_for_read_only_status(self):
        self.server_board.configure(dict(adb="ADB1"))
        self.server_board.run.adb = "ADB1 device"
        project_fixture(self.folder, sdk="SDK_MISSING")
        g = await self.grant(local=True)
        _, check = await self.attach(g)
        reply = await self.web(self.server, "check", **check)
        self.assertEqual((reply["result"]["code"],reply["result"]["sdk"]), ("OK","SDK_MISSING"))
        self.assertNotIn("PRIVATE_HINT", str(reply))
        self.assertNotIn(g["id"], str(await self.web(self.desktop)))
        self.assertFalse((await self.web(self.desktop, "check", **check))["ok"])
        self.assertFalse((await self.web(self.desktop, "check", **dict(check, target="program-"+"0"*64)))["ok"])

    async def test_shared_link_uses_its_own_grant_and_never_replays_after_reconnect(self):
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        self.connection = self.link.status()["program_link"]["connection"]
        grant = await self.grant()
        self.assertTrue(grant["target"].startswith("shared-"))
        _, check = await self.attach(grant)
        for manager in (self.server, self.desktop):
            self.assertEqual((await self.web(manager, "check", **check))["result"]["code"], "OK")
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        self.link.dispatch("station.connect", dict(self.cfg, share=True))
        await self.wait("online")
        self.assertEqual((await self.web(self.desktop, "check", **check))["code"], "SOURCE_CHANGED")
        self.assertFalse((await self.web(self.server, "check", **check))["ok"])
        self.assertEqual((self.folder/"calls").read_text().count("device status"), 2)

    async def test_concurrent_check_and_revocation_after_scan_discard_success(self):
        project_fixture(self.folder, pause=True)
        grant = await self.grant()
        _, check = await self.attach(grant)
        first = asyncio.create_task(self.web(self.desktop, "check", **check))
        try:
            for _ in range(200):
                if (self.folder/"scanned").exists():
                    break
                await asyncio.sleep(.01)
            self.assertTrue((self.folder/"scanned").exists())
            self.assertEqual((await self.web(self.server, "check", **check))["code"], "CHECK_BUSY")
            self.manager.call("program.revoke", id=grant["id"])
        finally:
            (self.folder/"release").touch()
        self.assertFalse((await first)["ok"])
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)
        self.assertEqual((self.folder/"calls").read_text().count("device status"), 1)

    async def test_denies_unapproved_worker_foreign_user_and_injected_commands(self):
        g = await self.grant(approve=False)
        self.assertEqual((await asyncio.to_thread(cli, self.home, "capabilities", remote=True))["result"]["web"], 1)
        for args in ((), ("--program", g["handle"], "--source", "another"), ("--program", g["handle"], "--", "ls")):
            invalid = await asyncio.to_thread(cli, self.home, "web", "serve", "--board", self.alias, *args,
                                              remote=True, expected=2)
            self.assertEqual(invalid["code"], "BAD_INPUT")
        _, denied = await self.start_project(self.folder, g, expected=False)
        self.assertEqual(denied["code"], "PENDING_APPROVAL")
        self.manager.call("program.approve", id=g["id"])
        with patch("boardduet.program_bridge.peer_uid", return_value=40002):
            _, wrong = await self.start_project(self.folder, g, expected=False)
            self.assertEqual(wrong["code"], "WRONG_ACCOUNT")
        _, check = await self.attach(g)
        _, duplicate = await self.start_project(self.folder, g, expected=False)
        self.assertEqual(duplicate["code"], "PROJECT_EXISTS")
        for forged in (dict(command="shell"), dict(path="/tmp/other"), dict(compiler="other"),
                       dict(session="admin"), dict(grant="0"*32), dict(project="../another"),
                       dict(connection="old"), dict(board="another")):
            with self.subTest(forged=forged):
                self.assertFalse((await self.web(self.desktop, "check", **dict(check, **forged)))["ok"])
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(self.manager.call, "pgs.check", **check)
        peer = self.server.stations._program_peer(g["target"])
        for action in ("pgs.list","pgs.check","pgs.screen","pgs.deploy","peer.pgs_list","peer.pgs_check",
                       "peer.pgs_screen","peer.pgs_deploy"):
            with self.assertRaises(ReplyError):
                await asyncio.to_thread(Client(peer).call, action, **check)
        with self.assertRaises(Fault):
            self.link.route(self.link.status()["devices"][0]["id"], "peer.pgs_list", {}, "web")
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(ProgramClient(g["handle"], self.alias, "pgsweb-" + "0"*32).call, "adb.version")
        self.assertFalse((self.folder/"calls").exists())
        self.assertFalse(self.b.programs.summary()[0].get("used"))

    async def test_worker_disconnect_or_forged_online_result_is_not_success(self):
        g = await self.grant()
        child, old = await self.attach(g)
        child.terminate()
        await child.wait()
        self.assertFalse((await self.web(self.server, "check", **old))["ok"])
        project_fixture(self.folder, forged=True)
        _, new = await self.attach(g)
        self.assertNotEqual(new["project"], old["project"])
        self.assertEqual((await self.web(self.server, "check", **old))["code"], "PROJECT_OFFLINE")
        self.assertEqual((await self.web(self.desktop, "check", **new))["code"], "UNVERIFIED_DEVICE")

    async def test_missing_and_incompatible_projects_and_closed_channel(self):
        g = await self.grant()
        _, check = await self.attach(g)
        self.cli.unlink()
        self.assertEqual((await self.web(self.desktop, "check", **check))["result"]["code"], "CLI_MISSING")
        self.cli.write_text('print("PRIVATE LOG" * 10000)')
        result = await self.web(self.desktop, "check", **check)
        self.assertEqual(result["result"]["code"], "CLI_INCOMPATIBLE")
        self.assertNotIn("PRIVATE", json.dumps(result))
        await asyncio.to_thread(self.manager.call, "station.program", enabled=False, connection=self.connection)
        self.assertFalse((await self.web(self.desktop, "check", **check))["ok"])
        self.assertFalse((await self.web(self.server, "check", **check))["ok"])

    async def test_screen_bound_to_project_session_recipient_and_private_review(self):
        reader = self.enterContext(patch("boardduet.screen.read_frame", side_effect=fake_frame))
        g = await self.grant(scope="screen")
        _, route = await self.attach(g)
        _, other = await self.attach(g, "Other")
        status = await self.web(self.desktop, "check", **route)
        self.assertTrue(status["result"]["screen"])
        shot = dict(route, request_id="a"*32)
        for forged in (dict(command="ls"), dict(recipient="agent"), dict(path="../"), dict(request_id="bad")):
            self.assertFalse((await self.web(self.desktop, "screen", step="request", **dict(shot, **forged)))["ok"])
        reply = await self.web(self.desktop, "screen", step="request", **shot)
        self.assertEqual(reply["result"]["state"], "pending")
        self.assertNotIn(shot["request_id"], str(self.b.programs.summary()))
        decision = dict(id=g["id"], shot=reply["result"]["id"], board=self.alias)
        with self.assertRaises(ReplyError):
            self.manager.call("program.approve_screen", **decision)
        self.assertFalse(request(self.server.server_port, "program.approve_screen", self.tokens[self.server],
                                 params=decision)["ok"])
        self.assertTrue(request(self.desktop.server_port, "program.approve_screen", self.tokens[self.desktop],
                                params=decision)["ok"])
        for service, bad in [(self.desktop, dict(shot, **other)), (self.desktop, dict(shot, request_id="b"*32)),
                             (self.server, shot)]:
            self.assertFalse((await self.web(service, "screen", step="capture", **bad))["ok"])
        spoof = ProgramClient(g["handle"], self.alias, "pgsweb-"+shot["request_id"])
        with self.assertRaises(ReplyError):
            await asyncio.to_thread(spoof.call, "screen.take", request_id=shot["request_id"])
        reader.assert_not_called()
        image = (await self.web(self.desktop, "screen", step="capture", **shot))["result"]["screenshot"]
        self.assertEqual(image["recipient"], "keyboard")
        self.assertNotIn(image["png"], str(await self.web(self.desktop)))
        self.assertFalse((await self.web(self.desktop, "screen", step="capture", **shot))["ok"])
        self.assertFalse((await self.web(self.desktop, "screen", step="request", **shot))["ok"])
        reader.assert_called_once()

    async def test_exited_project_does_not_leave_its_capture_pending(self):
        grant = await self.grant(scope="screen")
        child, first = await self.attach(grant)
        await self.web(self.desktop, "check", **first)
        original = await self.web(self.desktop, "screen", step="request", request_id="1"*32, **first)
        self.assertTrue(original["ok"], original)
        child.terminate()
        await child.wait()
        await self.web(self.desktop)
        _, second = await self.attach(grant)
        self.assertNotEqual(first["project"], second["project"])
        await self.web(self.desktop, "check", **second)
        fresh = await self.web(self.desktop, "screen", step="request", request_id="2"*32, **second)
        self.assertTrue(fresh["ok"], fresh)
        self.assertNotEqual(original["result"]["id"], fresh["result"]["id"])
        old = dict(id=grant["id"], shot=original["result"]["id"], board=self.alias)
        self.assertFalse(request(self.desktop.server_port, "program.approve_screen",
                                 self.tokens[self.desktop], params=old)["ok"])

    async def test_busy_project_does_not_cancel_an_approved_capture(self):
        grant = await self.grant(scope="screen")
        _, route = await self.attach(grant)
        await self.web(self.desktop, "check", **route)
        args = dict(route, request_id="e"*32)
        original = await self.web(self.desktop, "screen", step="request", **args)
        decision = dict(id=grant["id"], shot=original["result"]["id"], board=self.alias)
        self.assertTrue(request(self.desktop.server_port, "program.approve_screen",
                                self.tokens[self.desktop], params=decision)["ok"])
        with patch("boardduet.pgs.Project.check", side_effect=Fault("CHECK_BUSY","busy")):
            self.assertEqual((await self.web(self.desktop, "screen", step="capture", **args))["code"], "CHECK_BUSY")
        self.assertEqual(self.b.programs.summary()[0]["screen"]["state"], "approved")

    async def test_local_screen_cancel_new_request_and_no_fallback(self):
        self.server_board.configure(dict(adb="ADB1"))
        self.server_board.run.adb = "ADB1 device"
        reader = self.enterContext(patch("boardduet.screen.read_frame", side_effect=fake_frame))
        g = await self.grant(local=True, scope="screen")
        _, route = await self.attach(g)
        self.assertTrue((await self.web(self.server, "check", **route))["result"]["screen"])
        shot = dict(route, request_id="c"*32)
        old = (await self.web(self.server, "screen", step="request", **shot))["result"]
        self.assertEqual((await self.web(self.server, "screen", step="cancel", **shot))["result"]["state"], "cancelled")
        self.assertFalse((await self.web(self.server, "screen", step="capture", **shot))["ok"])
        shot["request_id"] = "d"*32
        new = (await self.web(self.server, "screen", step="request", **shot))["result"]
        for row, ok in ((old, False), (new, True)):
            decision = dict(board=self.alias, id=g["id"], shot=row["id"])
            self.assertIs(request(self.server.server_port, "program.approve_screen", self.tokens[self.server],
                                  params=decision)["ok"], ok)
        reader.assert_not_called()
        self.assertFalse((await self.web(self.desktop, "screen", step="capture", **shot))["ok"])
        result = await self.web(self.server, "screen", step="capture", **shot)
        self.assertEqual(result["result"]["screenshot"]["recipient"], "compiler")
        reader.assert_called_once()

    async def test_local_deployment_accepts_only_the_original_project_and_web_review(self):
        self.server_board.configure(dict(adb="ADB1"))
        self.server_board.run.adb = "ADB1 device"
        device = FakeDeployment()
        transport = self.enterContext(patch("boardduet.deployment.exchange", side_effect=device))
        g = await self.grant(local=True, scope="deploy")
        _, route = await self.attach(g)
        _, other = await self.attach(g, "Other")
        for r in (route, other):
            self.assertTrue((await self.web(self.server, "check", **r))["result"]["deploy"])
        submit = dict(route, step="submit", request_id="4"*32, pick=device.pick)
        for bad in (dict(step="apply"), dict(pick="launch:../menu"), dict(path="app.pgsapp"),
                    dict(accept=["unofficial"]), dict(command="install"), dict(key="publisher")):
            self.assertFalse((await self.web(self.server, "deploy", **dict(submit, **bad)))["ok"])
        self.assertFalse((await self.web(self.desktop, "deploy", **submit))["ok"])
        transport.assert_not_called()
        job = (await self.web(self.server, "deploy", **submit))["result"]["deployment"]
        self.assertEqual(job["state"], "pending")
        self.assertFalse((await self.web(self.server, "deploy", **dict(submit, **other)))["ok"])
        params = dict(id=g["id"], board=self.alias, job=job["job_id"], request_id=job["request_id"],
                      token=job["plan"]["token"], accept=["unofficial"])
        manager = Client(dict(port=self.server.server_port, token=self.server.secret), True, self.alias)
        with self.assertRaises(ReplyError):
            manager.call("program.approve_deploy", **params)
        self.assertFalse(device.applied)
        self.assertTrue(request(self.server.server_port, "program.approve_deploy",
                                self.tokens[self.server], params=params)["ok"])
        if worker := self.server_board.programs.worker:
            await asyncio.to_thread(worker.join, 2)
        self.assertEqual(manager.call("job.find", request_id=job["request_id"])["result"]["state"], "succeeded")
        self.assertEqual(len(device.applied), 1)
