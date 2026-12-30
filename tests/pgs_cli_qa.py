"""Opt-in cross-repo CLI checks. Real SSH/TLS and CLI subprocesses, no real hardware."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from boardduet.core import ROOT, Fault
from rkctl_remote import Client, program_socket
from tests.fakes import FakeDeployment, FakeFiles, FakeTools, fake_frame
from tests.fixtures import SSHFixture
from tests.test_direct import DirectFixture
from tests.test_programs import enroll
from tests.test_workstation import request


@unittest.skipUnless(sys.platform == "linux" and os.getenv("ESCREEN_TEST_CLI"), "set ESCREEN_TEST_CLI")
class PgsCLI(SSHFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cli = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True)
        self.server, desktop = self.start_server()
        self.desktop = desktop
        self.b.run = FakeTools()
        self.b.file_runner = FakeFiles()
        self.alias = self.b.cfg["board"]
        self.b.cfg.update(adb="ADB1")
        self.server_board.cfg.update(board=self.alias, adb="")
        self.server_board.run.adb = ""
        self.manager = Client(dict(port=desktop.server_port, token=desktop.secret), True, self.alias)
        self.compiler = Client(dict(port=self.server.server_port, token=self.server.secret), True, self.alias)
        await asyncio.to_thread(enroll, desktop)
        await asyncio.to_thread(enroll, self.server)
        self.link.dispatch("station.connect", self.cfg)
        await self.wait("online")
        connection = self.link.status()["program_link"]["connection"]
        await asyncio.to_thread(self.manager.call, "station.program", enabled=True, connection=connection)
        self.connection = self.link.status()["program_link"]["connection"]
        # The normal CI runner has a single UID. Neither client gets a profile.
        self.enterContext(patch("boardduet.program_bridge.program_uid", return_value=os.geteuid() or 20001))
        if os.geteuid() == 0:
            self.enterContext(patch("boardduet.program_bridge.peer_uid", return_value=20001))

    async def asyncTearDown(self):
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")

    async def grant(self, scope, local=False):
        if local:
            client = self.compiler
            result = client.call("program.request", target="local", user="builder", minutes=1440, scope=scope)
        else:
            client = self.manager
            result = await asyncio.to_thread(client.call, "program.request_connected", user="builder", minutes=1440,
                                             scope=scope, connection=self.connection)
        info = result["result"]
        client.call("program.approve", id=info["id"])
        return info

    async def run_device(self, grant, *args, station=None, error=None):
        process = await asyncio.create_subprocess_exec(
            str(self.cli), "device", *args, "--json", "--program", grant["handle"], "--board", self.alias,
            "--station", station or grant["target"], cwd=self.home,
            env=dict(PATH=os.defpath, PGS_RKCTL_REMOTE=str(ROOT / "rkctl_remote.py")),
            stdout=-1, stderr=-1)
        try:
            out, err = await asyncio.wait_for(process.communicate(), 30)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        self.assertEqual(process.returncode, 2 if error else 0, (out, err))
        self.assertFalse(err)
        self.assertNotIn(self.server.secret.encode(), out)
        reply = json.loads(out)
        if error:
            self.assertEqual(reply["errors"][0]["code"], error)
        else:
            self.assertEqual(reply["status"], "ok")
        return reply["result"]

    async def test_combined_modes_across_ssh_cli_and_web_project(self):
        grant = await self.grant("full")
        status = await self.run_device(grant, "status")
        for feature in ("can_query_version", "can_request_files", "can_request_screen", "can_deploy"):
            self.assertTrue(status[feature], status)
        for _ in range(2):
            self.assertEqual((await self.run_device(grant, "version"))["kernel"], "6.1.test")
        out = self.home / "output.bin"
        await self.run_device(grant, "fetch", "results.bin", "--request-id", "fetch-01", "--out", str(out))
        self.assertEqual(out.read_bytes(), FakeFiles.data)
        _, ready = await self.start_project(self.cli.parent.parent, grant)
        params = dict(grant=grant["id"], board=self.alias, compiler="connected", target=grant["target"],
                      connection=self.connection, project=ready["result"]["id"])
        async def web(action, **extra):
            return await asyncio.to_thread(self.link.compiler, action, dict(params, **extra), False)
        result = await web("pgs.check")
        self.assertTrue(result["screen"] and result["deploy"], result)
        with patch("boardduet.screen.read_frame", side_effect=fake_frame) as read:
            shot = dict(request_id="a"*32, policy="full")
            self.assertEqual((await web("pgs.screen", step="request", **shot))["state"], "approved")
            self.assertEqual((await web("pgs.screen", step="capture", **shot))["state"], "delivered")
            self.assertEqual(read.call_count, 1)
        device = FakeDeployment()
        with patch("boardduet.deployment.exchange", side_effect=device):
            submit = dict(step="submit", pick=device.pick, request_id="b"*32, policy="full")
            with self.assertRaises(Fault):
                await web("pgs.deploy", **dict(submit, policy="ask"))
            self.assertFalse(device.applied)
            await web("pgs.deploy", **submit)
            for _ in range(100):
                if not self.b.programs.worker:
                    break
                await asyncio.sleep(.02)
            self.assertEqual((await web("pgs.deploy", **submit))["deployment"]["state"], "succeeded")
            self.assertEqual(len(device.applied), 1)
        token = self.desktop.auth.unlock("127.0.0.1", dict(password="test-only"))
        def decide(action, **data):
            reply = request(self.desktop.server_port, "program."+action, token, params=dict(board=self.alias, **data))
            self.assertTrue(reply["ok"], reply)
        decide("mode", id=grant["id"], mode="ask", **{"from": "full"})
        self.assertEqual((await self.run_device(grant, "status"))["scope"], "ask")
        with self.assertRaises(Fault):
            await web("pgs.screen", step="request", request_id="c"*32, policy="full")
        self.assertEqual((await web("pgs.screen", step="request", request_id="d"*32, policy="ask"))["state"], "pending")
        await web("pgs.screen", step="cancel", request_id="d"*32, policy="ask")
        for allow in (True, False):
            task = asyncio.create_task(self.run_device(grant, "version", error=None if allow else "REJECTED"))
            for _ in range(200):
                if self.b.programs.command_summary() or task.done():
                    break
                await asyncio.sleep(.03)
            if task.done():
                self.fail(await task)
            review, = self.b.programs.command_summary()
            decide("approve_command" if allow else "reject_command", id=review["id"])
            result = await task
            if allow:
                self.assertEqual(result["kernel"], "6.1.test")

    async def test_same_alias_explicit_target_and_single_use(self):
        grant = await self.grant("version")
        self.assertTrue(grant["target"].startswith("program-"))
        self.assertFalse(self.server.stations.status()["devices"])
        with patch.object(self.b, "discover") as scan:
            await self.run_device(grant, "version", station="local", error="WRONG_STATION")
            scan.assert_not_called()
        # Only simulate the platform label here. The actual host is Linux.
        with patch("boardduet.programs.sys", SimpleNamespace(platform="win32")):
            remote = await self.run_device(grant, "status")
        self.assertEqual((remote["system"], remote["station"], remote["adb"]), ("win32", grant["target"], "online"))
        self.assertTrue(remote["can_query_version"])
        self.assertEqual((await self.run_device(grant, "version"))["kernel"], "6.1.test")
        await self.run_device(grant, "version", error="ALREADY_USED")
        self.server_board.configure(dict(adb="ADB1"))
        self.server_board.run.adb = "ADB1 device"
        local = await self.grant("version", local=True)
        self.assertEqual((await self.run_device(local, "status"))["station"], "local")
        self.assertEqual((await self.run_device(local, "version"))["kernel"], "6.1.test")
        await asyncio.to_thread(self.manager.call, "station.program", enabled=False, connection=self.connection)
        await self.run_device(grant, "status", error="STATION_OFFLINE")
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)

    async def test_web_project_uses_the_actual_compiler_cli_without_consuming_version(self):
        grant = await self.grant("version")
        worker, ready = await self.start_project(self.cli.parent.parent, grant)
        check = dict(board=self.alias, grant=grant["id"], project=ready["result"]["id"], target=grant["target"])
        for stations, source in ((self.link, "connected"), (self.server.stations, "local")):
            params = dict(check, compiler=source, connection=self.connection if source=="connected" else "")
            result = await asyncio.to_thread(stations.compiler, "pgs.check", params, source=="local")
            self.assertEqual(result["code"], "OK", result)
            self.assertTrue(result["version"])
            self.assertNotEqual(result["sdk"], "NOT_CHECKED")
        self.assertFalse(self.b.programs.summary()[0].get("used"))
        self.assertEqual((await self.run_device(grant, "version"))["kernel"], "6.1.test")
        self.manager.call("program.revoke", id=grant["id"])
        await asyncio.wait_for(worker.wait(), 6)

    def approve_file(self, grant, row):
        self.manager.call("program.approve_file", id=grant["id"], job=row["job_id"], request_id=row["request_id"])

    async def test_actual_screenshot_web_and_agent_use_the_same_cli(self):
        reader = self.enterContext(patch("boardduet.screen.read_frame", side_effect=fake_frame))
        grant = await self.grant("screen")
        _, ready = await self.start_project(self.cli.parent.parent, grant)
        target = dict(board=self.alias, grant=grant["id"], project=ready["result"]["id"], target=grant["target"])
        def approve(row, allow=True):
            self.b.programs.manage("program.approve_screen" if allow else "program.reject_screen",
                                   dict(board=self.alias, id=grant["id"], shot=row["id"]))
        images = []
        for stations, source, recipient in [(self.link, "connected", "keyboard"), (self.server.stations, "local", "compiler")]:
            params = dict(target, compiler=source, connection=self.connection if source=="connected" else "")
            check = await asyncio.to_thread(stations.compiler, "pgs.check", params, source=="local")
            self.assertTrue(check["screen"])
            async def shot(step):
                data = dict(params, step=step, request_id="a"*32 if source=="connected" else "b"*32)
                return await asyncio.to_thread(stations.compiler, "pgs.screen", data, source=="local")
            request = await shot("request")
            self.assertEqual((await shot("capture"))["state"], "pending")
            self.assertEqual(self.b.programs.summary()[0]["screen"]["recipient"], recipient)
            approve(request)
            image = (await shot("capture"))["screenshot"]
            self.assertEqual(image["recipient"], recipient)
            png = base64.b64decode(image["png"], validate=True)
            images.append(png)
            rgb = zlib.decompress(png[41:-16])
            self.assertEqual(len(rgb), (536*3+1)*240)
            self.assertEqual((rgb[1:4], rgb[1606:1609], rgb[-1608:-1605], rgb[-3:]),
                             (b"\xff\0\0", b"\0\xff\0", b"\0\0\xff", b"\xff\xff\xff"))
        self.assertEqual(images[0], images[1])
        for allow in (False, True):
            out = self.home/"screen.png"
            task = asyncio.create_task(self.run_device(grant, "screenshot", "--request-id", "agent-"+str(allow),
                                                       "--out", str(out), error=None if allow else "SCREEN_REJECTED"))
            for _ in range(250):
                row = self.b.programs.summary()[0]["screen"]
                if row["state"] == "pending":
                    break
                await asyncio.sleep(.02)
            self.assertEqual(row["recipient"], "agent")
            self.assertFalse(out.exists())
            self.assertEqual(reader.call_count, 2)
            approve(row, allow)
            result = await task
            self.assertNotIn("png", str(result))
            self.assertEqual(out.exists(), allow)
        self.assertEqual(images[0], out.read_bytes())
        self.assertEqual(reader.call_count, 3)
        self.assertFalse(self.b.notices.messages() or self.b.run.writes)

    async def test_fetch_bound_file_and_receipt(self):
        grant = await self.grant("files")
        out = self.home / "new output.bin"
        fetch = ("fetch", "example.bin", "--request-id", "read-01", "--out", str(out))
        row = (await self.run_device(grant, *fetch, "--submit-only"))["transfer"]
        self.assertEqual(row["state"], "pending")
        self.assertFalse(out.exists() or self.b.file_runner.calls)
        self.approve_file(grant, row)
        final = (await self.run_device(grant, *fetch))["transfer"]
        self.assertEqual(out.read_bytes(), FakeFiles.data)
        self.b.run.adb = ""
        receipt = await self.run_device(grant, "receipt", "--request-id", "read-01")
        self.assertEqual(receipt["transfer"], final)
        self.assertEqual(self.b.file_runner.calls, ["pull"])
        self.assertFalse(list(self.b.storage.exchange.iterdir()))

    @unittest.skipUnless(os.getenv("ESCREEN_TEST_PACKAGE") and os.getenv("ESCREEN_TEST_PUBLIC_KEY"),
                         "supply an offline test app and its verified public key")
    async def test_signed_app_staged_once_not_installed(self):
        app = Path(os.environ["ESCREEN_TEST_PACKAGE"]).resolve(strict=True)
        key = Path(os.environ["ESCREEN_TEST_PUBLIC_KEY"]).resolve(strict=True)
        grant = await self.grant("files")
        args = ("stage", str(app), "--public-key", str(key), "--request-id", "stage-01")
        row = (await self.run_device(grant, *args, "--submit-only"))["transfer"]
        self.assertFalse(self.b.file_runner.calls)
        self.assertEqual(row["sha256"], hashlib.sha256(app.read_bytes()).hexdigest())
        self.approve_file(grant, row)
        result = (await self.run_device(grant, *args))["transfer"]
        self.assertEqual(result["state"], "succeeded")
        self.assertFalse(result["install_attempted"])
        self.assertEqual((await self.run_device(grant, *args))["transfer"], result)
        self.assertEqual(self.b.file_runner.written, [app.read_bytes()])
        self.assertEqual(self.b.file_runner.calls, ["push"])

    @unittest.skipUnless(os.getenv("ESCREEN_TEST_PACKAGE") and os.getenv("ESCREEN_TEST_PUBLIC_KEY"),
                         "supply a test release directory with its signed index and runtime")
    async def test_signed_deployment_requires_physical_consent_and_exact_plan(self):
        app = Path(os.environ["ESCREEN_TEST_PACKAGE"]).resolve(strict=True)
        key = Path(os.environ["ESCREEN_TEST_PUBLIC_KEY"]).resolve(strict=True)
        if not (app.parent/"index.json").is_file():
            self.skipTest("deployment uses a complete test release")
        board = self.home/"staged-root"
        inbox = board/"tmp/boardduet"
        inbox.mkdir(parents=True, mode=0o700)
        apps = board/"usr/lib/pgs/apps"
        apps.mkdir(parents=True)
        digest = hashlib.sha256(app.read_bytes()).hexdigest()
        shutil.copyfile(app, inbox/(digest+".pgsapp"))
        tool = self.home/"adb"
        tool.write_text(f"""#!/usr/bin/env python3
import os,sys
assert sys.argv[1:] == ["-s","ADB1","shell","-T","-e","none","exec /usr/bin/pgs-pkg deploy"]
os.execl({str(self.cli.with_name("pgs-pkg"))!r},"pgs-pkg","--root",{str(board)!r},"deploy")
""")
        tool.chmod(0o700)
        self.b.tools["adb"] = tool
        grant = await self.grant("deploy")
        pick = "install:"+digest
        args = ("--pick", pick)
        await self.run_device(grant, "deploy-plan", *args, error="UNTRUSTED_SOURCE")
        source = json.loads((app.parent/"index.json").read_text())["source"]
        self.assertNotEqual(source, "official")
        config = board/"etc/pgs/sources.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps(dict(sources=[dict(id=source, public_key=key.read_text(), enabled=True,
                                                       priority=1, url="/offline/index.json")])))
        await self.run_device(grant, "deploy-plan", *args, error="MISSING_RUNTIME")
        for runtime in app.parent.glob("*.pgslib"):
            shutil.copyfile(runtime, inbox/runtime.name)
        plan = (await self.run_device(grant, "deploy-plan", *args))["deployment"]
        self.assertEqual(plan["risks"], ["unofficial"])
        self.assertEqual(plan["sha256"], digest)
        self.assertFalse((board/"userdata").exists())
        denied = (await self.run_device(grant, "deploy", *args, "--request-id", "agent-reject"))["deployment"]
        token = self.desktop.auth.unlock("127.0.0.1", dict(password="test-only"))
        def decide(row, allow):
            data = dict(board=self.alias, id=grant["id"], job=row["job_id"], request_id=row["request_id"],
                        token=row["plan"]["token"], accept=row["plan"]["risks"] if allow else [])
            reply = request(self.desktop.server_port, "program.approve_deploy" if allow else "program.reject_deploy",
                            token, params=data)
            self.assertTrue(reply["ok"], reply)
        decide(denied, False)
        receipt = await self.run_device(grant, "deploy-receipt", "--request-id", "agent-reject")
        self.assertEqual(receipt["deployment"]["state"], "rejected")
        self.assertFalse(list(apps.iterdir()) or (board/"userdata").exists())
        _, ready = await self.start_project(self.cli.parent.parent, grant)
        params = dict(grant=grant["id"], board=self.alias, compiler="connected", target=grant["target"],
                      connection=self.connection, project=ready["result"]["id"])
        async def web(action, **extra):
            return await asyncio.to_thread(self.link.compiler, action, dict(params, **extra), False)
        self.assertTrue((await web("pgs.check"))["deploy"])
        items = (await web("pgs.deploy", step="list", request_id="1"*32))["deployment"]["items"]
        self.assertEqual(items[0]["pick"], pick)
        row = (await web("pgs.deploy", step="submit", pick=pick, request_id="2"*32))["deployment"]
        self.assertEqual(row["plan"], plan)
        self.assertFalse(list(apps.iterdir()))
        decide(row, True)
        for _ in range(200):
            if not self.b.programs.worker:
                break
            await asyncio.sleep(.03)
        job = self.manager.call("job.find", request_id="2"*32)["result"]
        self.assertEqual(job["state"], "succeeded", job)
        self.assertEqual(job["verified"], "installed")
        self.assertEqual(json.loads((apps/plan["app"]/"info.json").read_text())["version"], plan["version"])
        self.assertEqual((await web("pgs.deploy", step="submit", pick=pick, request_id="2"*32))["deployment"]["state"],
                         "succeeded")
        await self.run_device(grant, "deploy-plan", *args, error="ALREADY_INSTALLED")
        self.assertFalse(self.b.run.writes or self.server_board.run.writes)


@unittest.skipUnless(os.getenv("ESCREEN_TEST_CLI"), "set ESCREEN_TEST_CLI")
class DirectCLI(DirectFixture):
    async def device(self, *args, error=None):
        cli = Path(os.environ["ESCREEN_TEST_CLI"]).resolve(strict=True)
        entry = program_socket(self.row["handle"]).parent/"run.py"
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", str(entry), "device", *args, "--json",
            cwd=cli.parent.parent, env=dict(PATH=os.defpath), stdout=-1, stderr=-1)
        try:
            out, err = await asyncio.wait_for(process.communicate(), 30)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        self.assertFalse(err)
        self.assertEqual(process.returncode, 2 if error else 0, out[:500])
        reply = json.loads(out)
        if error:
            self.assertEqual(reply["errors"][0]["code"], error)
        else:
            self.assertEqual(reply["result"]["program_id"], self.row["id"])
            self.assertEqual(reply["result"]["station"], self.row["target"])
        return reply["result"]

    async def test_direct_context_file_and_screen(self):
        self.row = await self.grant("full")
        self.assertEqual((await self.device("status"))["adb"], "online")
        self.assertEqual((await self.device("version"))["kernel"], "6.1.test")
        dest = self.home/"data.bin"
        await self.device("fetch", "data.bin", "--out", str(dest), "--request-id", "file-direct")
        self.assertEqual(dest.read_bytes(), FakeFiles.data)
        with patch("boardduet.screen.read_frame", side_effect=fake_frame):
            await self.device("screenshot", "--out", str(self.home/"frame.png"), "--request-id", "frame-direct")
            target = dict(grant=self.row["id"], target=self.row["target"])
            root = Path(os.environ["ESCREEN_TEST_CLI"]).resolve().parent.parent
            target.update(await self.web("attach", **target, folder=str(root)))
            self.assertTrue((await self.web("check", **target))["screen"])
            params = dict(target, policy="full", request_id="c"*32)
            await self.web("screen", **params, step="request")
            res = await self.web("screen", **params, step="capture")
            self.assertEqual(base64.b64decode(res["screenshot"]["png"]), (self.home/"frame.png").read_bytes())
        with patch("boardduet.deployment.exchange", side_effect=Fault("PKG_UNAVAILABLE", "old firmware")):
            await self.device("deploy-list", error="PKG_UNAVAILABLE")
            with self.assertRaises(Fault) as unavailable:
                await self.web("deploy", **target, step="list", policy="full", request_id="d"*32)
            self.assertEqual(unavailable.exception.code, "PKG_UNAVAILABLE")
        self.assertFalse(self.b.run.writes)

    @unittest.skipUnless(all(os.getenv(k) for k in ("ESCREEN_TEST_PACKAGE", "ESCREEN_TEST_UPGRADE_PACKAGE",
                                                   "ESCREEN_TEST_PUBLIC_KEY")), "supply two signed app versions")
    async def test_direct_signed_update_launch_and_rollback(self):
        # Real CLI, package manager, signatures, slot switch and receipts. The
        # only fake device components are ADB, the filesystem transport and menu.
        self.row = await self.grant("full")
        cli = Path(os.environ["ESCREEN_TEST_CLI"]).resolve()
        pub = Path(os.environ["ESCREEN_TEST_PUBLIC_KEY"]).resolve(strict=True)
        versions = [Path(os.environ[k]).resolve(strict=True) for k in
                    ("ESCREEN_TEST_PACKAGE", "ESCREEN_TEST_UPGRADE_PACKAGE")]
        board = self.home/"test-root"
        inbox = board/"tmp/boardduet"
        inbox.mkdir(mode=0o700, parents=True)
        apps = board/"usr/lib/pgs/apps"
        apps.mkdir(parents=True)
        config = board/"etc/pgs/sources.json"
        config.parent.mkdir(parents=True)
        source = json.loads((versions[0].parent/"index.json").read_text())["source"]
        self.assertNotEqual(source, "official")
        if source.startswith("dev-"):
            index = versions[0].parent/"index.json"
            app = json.loads(index.read_text())["apps"][0]["manifest"]["id"]
            der = subprocess.check_output(["openssl", "pkey", "-pubin", "-in", pub, "-outform", "DER"])
            fingerprint = hashlib.sha256(der).hexdigest()
            def trust(name, pin):
                return subprocess.run([cli.with_name("pgs-pkg"), "--root", board, "source", "trust-dev",
                                       name, index, "--fingerprint", pin], capture_output=True)
            self.assertNotEqual(trust(app, fingerprint[:24]+"0"*40).returncode, 0)
            self.assertNotEqual(trust("other", fingerprint).returncode, 0)
            self.assertFalse(config.exists())
            result = trust(app, fingerprint)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(config.read_text())["sources"][0]["apps"], [app])
            self.assertNotEqual(trust(app, fingerprint).returncode, 0)
        else:
            config.write_text(json.dumps(dict(sources=[dict(id=source, public_key=pub.read_text(), enabled=True,
                                                            priority=1, url="/offline/index.json")])))
        for file in versions[0].parent.glob("*.pgslib"):
            shutil.copyfile(file, inbox/file.name)

        def send(tool, row, path, cancelled):
            self.assertEqual(row["direction"], "push")
            with (inbox/Path(row["path"]).name).open("xb") as out:
                out.write(path.read_bytes())
            return path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()
        self.b.file_runner = send
        tool = self.home/"adb"
        tool.write_text(f"""#!/usr/bin/env python3
import runpy, sys
from pathlib import Path
assert sys.argv[1:] == ["-s","ADB1","shell","-T","-e","none","exec /usr/bin/pgs-pkg deploy"]
sys.dont_write_bytecode=True
sys.path.insert(0,{str(cli.parent)!r})
from pgs_pkg import launch
root=Path({str(board)!r})
launch.available=lambda target: target==root
launch.start=lambda target, app: (root/"menu-test").write_text(app)
sys.argv=[{str(cli.with_name('pgs-pkg'))!r},"--root",str(root),"deploy"]
runpy.run_path(sys.argv[0],run_name="__main__")
""")
        tool.chmod(0o700)
        self.b.tools["adb"] = tool

        async def deploy(pick, key, expected="installed"):
            args = ("deploy", "--pick", pick, "--request-id", key)
            plan = (await self.device("deploy-plan", "--pick", pick))["deployment"]
            record = (await self.device(*args))["deployment"]
            self.assertEqual(record["plan"], plan)
            for _ in range(100):
                if not self.b.programs.worker:
                    break
                await asyncio.sleep(.03)
            final = (await self.device("deploy-receipt", "--request-id", key))["deployment"]
            self.assertEqual(final["state"], "succeeded", final)
            self.assertEqual(final["verified"], expected)
            self.assertEqual((await self.device(*args))["deployment"], final)
            return plan

        plans = []
        for index, path in enumerate(versions):
            result = await self.device("stage", str(path), "--public-key", str(pub), "--request-id", f"stage-{index}")
            self.assertFalse(result["transfer"]["install_attempted"])
            pick = "install:"+hashlib.sha256(path.read_bytes()).hexdigest()
            plans.append(await deploy(pick, f"install-{index}"))
        app = plans[0]["app"]
        self.assertEqual(plans[1]["current"], plans[0]["version"])
        self.assertNotEqual(plans[0]["version"], plans[1]["version"])
        await deploy("launch:"+app, "launch-1", "running")
        self.assertEqual((board/"menu-test").read_text(), app)
        rollback = await deploy("rollback:"+app, "rollback-1")
        self.assertEqual(rollback["version"], plans[0]["version"])
        self.assertEqual(json.loads((apps/app/"info.json").read_text())["version"], plans[0]["version"])


if __name__ == "__main__":
    unittest.main()
