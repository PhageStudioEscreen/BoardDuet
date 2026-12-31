import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from boardduet import dev_host, dev_sources, editor, simulator
from boardduet.core import Fault
from tests.catalog_fixture import catalog
from boardduet.development import Development
from tests.fixtures import SSHFixture, enroll, listener


class DevelopmentTests(SSHFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.service = self.enterContext(listener(self.b))
        self.token = await asyncio.to_thread(enroll, self.service)
        self.dev = self.service.development
        self.enterContext(patch.object(dev_sources, "fetch", return_value=json.dumps(catalog()).encode()))
        self.root = self.home/"escreen"
        (self.root/"tools").mkdir(parents=True)
        (self.root/"tools/escreen").touch()
        (self.root/"apps/demo").mkdir(parents=True)

    def select(self, **extra):
        return self.dev.request(dict(dict(mode="local", op="select", folder=str(self.root), trust=True), **extra))

    @unittest.skipUnless(sys.platform in ("win32","linux"), "Local workspaces")
    async def test_local_restore_is_bound_to_directory_and_not_grant(self):
        with self.assertRaises(Fault):
            self.select(trust=False)
        row = self.select()["profile"]
        self.assertFalse(self.b.programs.grants)
        self.assertEqual(Development(self.service).status()["local"], row)
        self.assertEqual(self.select(restore=True, id=row["id"])["profile"], row)
        self.assertFalse(self.b.cfg["adb"])
        with self.assertRaises(Fault):
            self.select(folder=str(self.home), create=True)
        self.root.rename(self.home/"original")
        self.root.mkdir()
        (self.root/"apps").mkdir()
        (self.root/"tools").mkdir()
        (self.root/"tools/escreen").touch()
        with self.assertRaises(Fault):
            self.select(restore=True, id=row["id"])
        with self.assertRaises(Fault):
            self.dev.request(dict(op="doctor", id=row["id"]))
        self.assertEqual(self.dev.status()["local"], row)

    async def test_progress_never_persists_password(self):
        self.dev.request(dict(op="progress", mode="remote", step=3, paused=True, password="do-not-store"))
        self.assertEqual(json.loads(self.dev.path.read_text()), dict(progress=dict(mode="remote", step=3, paused=True)))

    async def test_firmware_open_requires_owner_action_and_keeps_application_selection(self):
        before = dict(self.dev.data)
        with patch.object(self.dev,"container") as container, patch("boardduet.editor.discover",return_value=None), \
                patch("boardduet.dev_volume.open_firmware",return_value=dict(editor=False)) as launch:
            for params in ({},dict(confirm=1),dict(confirm=True,folder="C:/work"),dict(confirm=True,cmd="test")):
                with self.assertRaises(Fault):
                    self.dev.request(dict(op="firmwareWorkspace",**params))
            container.assert_not_called()
            self.dev.request(dict(op="firmwareWorkspace",board="test",confirm=True))
            launch.assert_called_once_with(container.return_value,None)
            self.assertEqual(self.dev.data,before)

    async def test_catalog_and_install_requests_are_separate_and_bound_to_the_selection(self):
        with patch.object(self.dev, "container") as make, patch.object(self.dev.assets, "start") as start:
            c = make.return_value
            c.catalog = catalog()
            c.selection = "c"*64
            c.query_catalog.return_value = dict(catalogId=c.selection)
            with self.assertRaises(Fault):
                self.dev.request(dict(op="catalog", url="https://example.invalid"))
            response = self.dev.request(dict(op="catalog", refresh=True))
            selected = response["assets"]["catalogId"]
            c.query_catalog.assert_called_once_with(True)
            start.assert_not_called()
            params = dict(op="prepareAsset", asset="image", confirm=True)
            for fields in ({}, dict(catalogId="stale"), dict(catalogId=selected, url="untrusted")):
                with self.assertRaises(Fault):
                    self.dev.request(dict(params, **fields))
            start.assert_not_called()
            self.dev.request(dict(params, catalogId=selected))
            start.assert_called_once_with(c, "image", False)

    async def test_windows_checks_and_gets_project_without_host_git(self):
        from boardduet import dev_volume, dev_tools, windows_host
        volume = "bd-escreen-"+"a"*24
        checkout = dict(root="/work/escreen", volume=volume, inode=471)
        def fetch(container, data):
            self.assertEqual(container, image)
            if data["op"]=="inspect":
                self.assertEqual(data["folder"],volume)
            else:
                self.assertEqual(data["sources"], dev_sources.checkout(self.dev.asset_dir))
            return dict(checkout=checkout, writable=True, modules=True, free=123456)
        with patch("boardduet.development.sys.platform","win32"), \
                patch.object(editor,"discover",return_value=Path("Code.exe")), \
                patch.object(windows_host,"docker",return_value={"engine":"ok"}), \
                patch.object(self.dev,"container") as make, patch.object(dev_volume,"run",side_effect=fetch) as run, \
                patch.object(dev_tools,"version",side_effect=AssertionError("host Git probe")), \
                patch.object(dev_tools,"winget",side_effect=AssertionError("WinGet probe")), \
                patch.object(dev_host,"executable",side_effect=AssertionError("host Git")):
            image = make.return_value
            image.catalog = {}
            image.status.return_value = dict(image=True,sdk=False)
            tools = self.dev.request(dict(op="tools",mode="local"))
            self.assertEqual(set(tools),{"editor","containers","docker","assets"})
            record = self.select(folder="",create=True)
            self.dev.request(dict(op="modules",id=record["profile"]["id"]))
            self.select(folder=volume,restore=True,id=record["profile"]["id"])
            self.assertEqual([c.args[1]["op"] for c in run.call_args_list],["clone","modules","inspect"])
            with self.assertRaises(Fault):
                self.select(folder="C:/user",restore=True,id=record["profile"]["id"])

    @unittest.skipUnless(sys.platform in ("win32","linux"), "Local workspaces")
    async def test_no_switch_while_writing(self):
        self.b.active = "flash"
        try:
            with self.assertRaises(Fault):
                self.select()
            self.assertNotIn("active", self.dev.status())
        finally:
            self.b.active = None

    @unittest.skipUnless(sys.platform == "linux", "Linux test SSH server")
    async def test_grant_free_ssh_and_switch(self):
        self.enable_direct()
        local = self.select()["profile"]
        self.link = self.service.stations
        self.link.dispatch("station.connect", dict(self.cfg, direct=True))
        await self.wait("online")
        tag = self.link.direct.tag
        params = dict(mode="remote", connection=tag)
        env = await asyncio.to_thread(self.dev.request, dict(op="environment", **params))
        self.assertEqual(env["system"], "linux")
        for added in (True, False):
            result = await asyncio.to_thread(self.dev.request, dict(op="key", connection=tag))
            self.assertEqual(result["added"], added)
        self.assertEqual((self.home/".ssh/authorized_keys").read_text().count(" BoardDuet"), 1)
        self.assertNotIn(self.cfg["password"], self.link.file.read_text())
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")
        self.link.dispatch("station.connect", dict(host=self.cfg["host"], port=self.cfg["port"], direct=True))
        await self.wait("online")
        self.assertNotEqual(self.link.direct.tag, tag)
        tag = params["connection"] = self.link.direct.tag
        row = (await asyncio.to_thread(self.select, **params))["profile"]
        self.assertEqual(row["user"], self.ssh.login)
        request = dict(op="repository",scope="app",id=row["id"],**params)
        state = await asyncio.to_thread(self.dev.request,request)
        self.assertEqual(state["problem"],"NOT_GIT")
        with self.assertRaises(Fault):
            await asyncio.to_thread(self.dev.request,dict(request,connection="stale"))
        items = await asyncio.to_thread(simulator.list_apps, self.service,
                                        dict(connection=tag, development=row["id"], board=self.b.cfg["board"]))
        self.assertIn("demo", items["apps"])
        self.assertFalse(self.b.programs.grants)
        self.assertEqual(self.select(restore=True, id=local["id"])["profile"], local)
        self.assertEqual(self.dev.status()["remote"], row)
        with self.assertRaises(Fault):
            self.dev.resolve(row["id"], tag)
        self.link.dispatch("station.disconnect", {})
        await self.wait("idle")

    async def test_editor_launch_keeps_remote_identity(self):
        profile = dict(mode="remote", user="dev", host="dev@lab", port=2222, checkout=dict(root="/a b/#demo"))
        with patch("boardduet.editor.launch") as launch:
            editor.open_project(Path("/usr/bin/code"), profile)
        url = launch.call_args.args[0][-1]
        self.assertTrue(url.endswith("/a%20b/%23demo"))
        self.assertEqual(json.loads(bytes.fromhex(url.split("+")[1].split("/")[0])),
                         dict(hostName="lab", port=2222, user="dev"))

    @unittest.skipUnless(sys.platform == "linux", "Isolated Linux test SSH server")
    async def test_registration_uses_same_ssh_account_and_key(self):
        from boardduet import developer_identity as di, registration
        self.enable_direct()
        self.link = self.service.stations
        self.link.dispatch("station.connect",dict(self.cfg,direct=True))
        await self.wait("online")
        try:
            tag=self.link.direct.tag
            profile=(await asyncio.to_thread(self.select,mode="remote",connection=tag))["profile"]
            directory=self.home/".config/escreen/development"
            directory.mkdir(mode=0o700,parents=True)
            key=di.Ed25519PrivateKey.generate()
            di.write_new(directory/"developer-v1.key",di.private_bytes(key))
            async def call(op,**fields):
                values=dict(op=op,id=profile["id"],connection=tag)
                return await asyncio.to_thread(self.service.developer_identity.request,dict(values,**fields),self.token,"test")
            info=await call("compilerInfo")
            self.assertEqual(info["fingerprint"],di.fingerprint(key))
            self.assertNotIn("signature",info)
            with self.assertRaises(Fault):
                await call("compilerApply",fingerprint=info["fingerprint"])
            with self.assertRaises(Fault):
                await call("compilerApply",fingerprint="0"*64,confirm=True)
            proof=await call("compilerApply",fingerprint=info["fingerprint"],confirm=True)
            self.assertEqual(proof,registration.local(self.service.auth.account,key))
            self.assertFalse(self.b.programs.grants)
            with self.assertRaises(Fault):
                await call("compilerInfo",connection="stale")
        finally:
            self.link.dispatch("station.disconnect",{})
            await self.wait("idle")

    async def test_tools_manual_and_local_no_ssh(self):
        with self.assertRaises(Fault):
            editor.discover(str(self.home/"missing"), True)
        with patch("shutil.which", side_effect=AssertionError):
            self.assertEqual(editor.tools(None, False), dict(editor=""))
        self.assertNotIn("password", dev_host.environment())

    @unittest.skipUnless(sys.platform == "linux", "Native development")
    async def test_switch_checks_before_replacing_active_checkout(self):
        active = self.select()["profile"]
        other = self.home/"other"
        (other/"tools").mkdir(parents=True)
        (other/"apps").mkdir()
        (other/"tools/escreen").touch()
        draft = self.select(folder=str(other), stage=True)["profile"]
        self.assertEqual(self.dev.status()["local"], active)
        with self.assertRaises(Fault):
            self.dev.request(dict(op="doctor", id=draft["id"]))
        self.assertEqual(self.dev.status()["local"], active)
        self.assertEqual(Development(self.service).status()["candidate"], draft)
        with self.assertRaises(Fault):
            self.dev.request(dict(op="open", id=draft["id"]))
        self.dev.request(dict(op="activate", id=draft["id"]))
        self.assertEqual(self.dev.status()["local"], draft)
        with self.assertRaises(Fault):
            self.dev.request(dict(op="open", id=active["id"]))

    @unittest.skipUnless(sys.platform == "linux", "Git on development host")
    async def test_clone_and_nonempty_module_preserved(self):
        import subprocess
        source = self.home/"source"
        source.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.email=test@example.invalid",
                                            "-c", "user.name=Test", *args], cwd=source)
        git("init", "-q", "-b", "master")
        git("commit", "-qm", "incomplete", "--allow-empty")
        dest = self.home/"work"
        dest.mkdir()
        config = dict(dev_sources.checkout(self.dev.asset_dir), repository=str(source))
        with patch.object(dev_sources, "checkout", return_value=config):
            with self.assertRaises(Fault) as partial:
                self.select(folder=str(dest), create=True)
            self.assertEqual(partial.exception.code, "REPO_PARTIAL")
            self.assertEqual(list(dest.iterdir()), [])
            for name in dev_host.REQUIRED:
                path = source/name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("source")
            for path, url in config["submodules"].items():
                git("config", "-f", ".gitmodules", "submodule."+path+".path", path)
                git("config", "-f", ".gitmodules", "submodule."+path+".url", url)
                git("update-index", "--add", "--cacheinfo", "160000", "a"*40, path)
            git("add", ".gitmodules", *dev_host.REQUIRED)
            git("commit", "-qm", "complete")
            row = self.select(folder=str(dest), create=True)
        self.assertEqual(row["revision"], git("rev-parse", "HEAD").decode().strip())
        file = dest/"escreen/lvgl/modified"
        file.write_text("work in progress")
        with self.assertRaises(Fault):
            self.dev.request(dict(op="modules", id=row["profile"]["id"]))
        self.assertEqual(file.read_text(), "work in progress")
        with self.assertRaises(Fault):
            self.select(folder=str(dest), create=True)
        self.assertEqual(file.read_text(), "work in progress")

    async def test_linux_uses_native_before_docker(self):
        checkout = dev_host.inspect(self.root)["checkout"]
        with patch.object(dev_host, "cli", return_value=dict(compiler="arm-buildroot-linux-gnueabihf", sysroot=True)), \
                patch.object(dev_host, "docker_engine") as engine:
            self.assertTrue(dev_host.run(dict(op="doctor", checkout=checkout))["sdk"])
            engine.assert_not_called()

    async def test_onboarding_is_not_inferred_from_unfinished_progress(self):
        self.dev.request(dict(op="progress", mode="remote", step=3, paused=True))
        self.assertNotIn("onboarding", Development(self.service).status())
        with self.assertRaises(Fault):
            self.dev.request(dict(op="onboarding", id="not-an-active-checkout"))
        self.dev.request(dict(op="onboarding", manual=True))
        status = Development(self.service).status()
        self.assertEqual(status["onboarding"], "manual")
        self.assertEqual(status["progress"]["step"], 3)
        self.assertNotIn("active", status)
        self.assertNotIn("checked_id", status)

    async def test_resume_input_is_scoped_to_the_current_step(self):
        self.dev.request(dict(op="progress", mode="remote", step=3, resume=True,
                              address="lab", user="builder", port="2202", password="not-stored"))
        self.assertEqual(Development(self.service).status()["progress"], dict(
            mode="remote", step=3, resume=True, paused=False, address="lab", user="builder", port="2202"))
        self.dev.request(dict(op="progress", mode="local", step=4, resume=True,
                              folder=str(self.root), create=False, user="builder"))
        self.assertEqual(Development(self.service).status()["progress"], dict(
            mode="local", step=4, resume=True, paused=False, folder=str(self.root), create=False))
        self.dev.request(dict(op="progress", mode="local", step=4, resume=True, paused=True))
        self.assertNotIn("resume", self.dev.status()["progress"])
