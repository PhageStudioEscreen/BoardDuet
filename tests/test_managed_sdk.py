"""Real private filesystem slots, a tiny offline SDK bootstrap, no board or Docker."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from boardduet import dev_sources, editor
from boardduet.core import Fault
from boardduet.development import Development
from tests.catalog_fixture import catalog

if sys.platform == "linux":
    from boardduet import sdk_host as host


FILES = {
    "prepare.py": b"""
from pathlib import Path
import sys
if '--sync' in sys.argv:
    Path('.repo').mkdir()
    Path('.repo/sdk.xml').touch()
    Path('.repo/manifest.xml').symlink_to('sdk.xml')
    Path('build.sh').touch()
    Path('buildroot').mkdir()
    Path('buildroot/Makefile').touch()
elif '--verify' not in sys.argv or Path('damaged').exists():
    sys.exit(1)
""",
    "default.xml": b'<manifest><project name="buildroot"/></manifest>',
    "sdk.lock.json": b'{"parts":[{"name":"seed.tar.gz","size":1}]}',
}


def release(letter="a"):
    sha = hashlib.sha256(b"".join(hashlib.sha256(data).digest() for data in FILES.values())).hexdigest()
    return dict(repository="https://github.com/PhageStudioEscreen/sdk.git", revision=letter*40,
                sha256=sha, projects=1, size=1)


def project(root):
    for path in ("tools/escreen", "lvgl/lvgl.h", "modules/cherryrb/chry_ringbuffer.h", "apps/user"):
        (root/path).parent.mkdir(parents=True, exist_ok=True)
        (root/path).write_text("user contents")


class Channel(unittest.TestCase):
    def test_invalid_full_sdk_pins(self):
        for value in [None, {}, dict(release(), repository="https://example.org/sdk.git"),
                      dict(release(), revision="main"),dict(release(), size=True),dict(release(), projects=-1),
                      dict(release(), sha256="x"*64),dict(release(), script="install.sh")]:
            with self.subTest(value=value), self.assertRaises(Fault):
                dev_sources.validate(dict(catalog(), full=value))


@unittest.skipUnless(sys.platform == "linux", "Native Linux slots")
class Slots(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.parent/host.FULL
        self.params = dict(scope="full",parent=str(self.parent))
        self.enterContext(patch.object(shutil,"which",return_value="/bin/found"))

    def plan(self, letter):
        row = host.operate(dict(self.params,op="probe"))
        self.params.update(inode=row["inode"],current=row["current"],spec=release(letter))
        host.operate(dict(self.params,op="init"))
        slot = self.root/host.STORE/host.key("full", self.params["spec"])/"sdk"
        slot.mkdir()
        for path, data in FILES.items():
            (slot/path).write_bytes(data)
        return slot

    def step(self, op):
        return host.run(dict(self.params,op=op))

    def test_staged_update_keeps_old_changes_cache_and_project(self):
        first = self.plan("a")
        project(self.root/"escreen")
        for op in ("fetch","sync","activate"):
            self.assertNotIn("error", self.step(op))
        (first/"my-change").write_text("local changes")
        (first/"buildroot/output").mkdir()
        previous = dict(self.params)
        second = self.plan("b")
        (second/"prepare.py").write_text("raise RuntimeError()")
        self.assertEqual(self.step("fetch"), dict(error="SDK_INTEGRITY"))
        self.assertEqual(self.step("sync"), dict(error="SDK_INTEGRITY"))
        (second/"prepare.py").write_bytes(FILES["prepare.py"])
        self.assertEqual(self.step("sync"), {})
        (second/"damaged").touch()
        self.assertEqual(self.step("activate"), dict(error="SDK_VERIFY"))
        self.assertEqual((self.root/"sdk").resolve(), first)
        (second/"damaged").unlink()
        self.assertEqual(self.step("activate")["current"]["version"], "b"*12)
        self.assertEqual((self.root/"sdk").resolve(), second)
        self.assertEqual((second.parent/"escreen").resolve(), self.root/"escreen")
        self.assertEqual((first/"my-change").read_text(), "local changes")
        self.assertTrue((first/"buildroot/output").is_dir())
        self.assertEqual((self.root/"escreen/apps/user").read_text(), "user contents")
        self.assertEqual(host.run(dict(previous, op="activate")), dict(error="SDK_CHANGED"))
        self.assertEqual(self.step("activate"), dict(error="SDK_CHANGED"))

    def test_unmanaged_roots_and_non_owned_links_never_replaced(self):
        self.root.mkdir()
        (self.root/"notes").write_text("untouched")
        self.assertEqual(self.step("probe"), dict(error="SDK_EXTERNAL"))
        self.params["scope"]="app"
        link = self.parent/"sdk"
        link.symlink_to(self.root)
        self.assertEqual(self.step("probe"), dict(error="SDK_EXTERNAL"))
        self.assertEqual((link/"notes").read_text(), "untouched")
        self.assertFalse((self.parent/host.STORE).exists())

    def test_app_digest_mismatch_and_low_space(self):
        self.params.update(scope="app", spec=dict(catalog()["sdk"],size=1),current=None,inode=self.parent.stat().st_ino)
        with patch.object(shutil,"disk_usage",return_value=SimpleNamespace(free=0)):
            self.assertEqual(self.step("init"),dict(error="SDK_SPACE"))
        self.step("init")
        slot = self.parent/host.STORE/host.key("app",self.params["spec"])
        (slot/"toolchain.part").write_bytes(b"x")
        self.assertEqual(self.step("fetch"),dict(error="SDK_INTEGRITY"))
        self.assertFalse((self.parent/"sdk").exists())

    def test_native_app_switch_validates_compiler_and_preserves_old_sdk(self):
        if not Path("/usr/bin/zstd").exists():
            self.skipTest("requires zstd")
        project(self.parent/"escreen")
        build = self.parent/"archive"
        tools = build/"buildroot/output/rk3506"
        for folder in ("host/bin","staging/usr/include","staging/usr/lib"):
            (tools/folder).mkdir(parents=True)
        gcc = tools/"host/bin/arm-buildroot-linux-gnueabihf-gcc"
        cmake = tools/"host/bin/cmake"
        cmake.write_text("#!/bin/sh\nexit 0\n")
        cmake.chmod(0o755)
        self.params.update(scope="app",current=None,inode=self.parent.stat().st_ino)
        archive=self.parent/"test.tar.zst"
        for version,target in (("1.0.0","arm-buildroot-linux-gnueabihf"),("1.1.0","wrong"),
                               ("1.2.0","arm-buildroot-linux-gnueabihf")):
            gcc.write_text('#!/bin/sh\ncase "$1" in -dumpmachine) echo '+target+
                           ';; -print-sysroot) echo "$PWD/staging";; esac\n# '+version)
            gcc.chmod(0o755)
            subprocess.run(["tar","--zstd","-cf",archive,"."],cwd=build,check=True)
            original=catalog()["sdk"]
            spec=dict(original,url=original["url"].replace("2.3.4",version),size=archive.stat().st_size,
                      sha256=host.digest(archive))
            self.params.update(spec=spec,current=self.step("probe")["current"])
            self.assertEqual(self.step("init")["root"],str(self.parent))
            slot=self.parent/host.STORE/host.key("app",spec)
            archive.rename(slot/"toolchain.part")
            if target=="wrong":
                self.assertEqual(self.step("fetch"),dict(error="SDK_VERIFY"))
                self.assertEqual((self.parent/"sdk").resolve(),first)
                continue
            self.assertNotIn("error",self.step("fetch"))
            self.assertEqual(self.step("activate")["current"]["version"],version)
            if version=="1.0.0":
                first=(self.parent/"sdk").resolve()
                initial=spec
        self.assertTrue(first.is_dir())
        self.assertNotEqual((self.parent/"sdk").resolve(),first)
        self.assertEqual((self.parent/"escreen/apps/user").read_text(),"user contents")
        live=self.step("probe")["current"]
        self.params.update(current=live,installedInode=live["inode"])
        self.assertEqual(self.step("remove"),dict(error="SDK_IN_USE"))
        self.params.update(spec=initial)
        self.assertEqual(self.step("remove"),dict(error="SDK_CHANGED"))
        self.params.update(installedInode=first.stat().st_ino)
        self.assertEqual(self.step("checkRemoval"),{})
        self.assertEqual(self.step("remove"),{})
        self.assertFalse(first.exists())
        self.assertEqual(self.step("probe")["current"],live)
        self.assertEqual((self.parent/"escreen/apps/user").read_text(),"user contents")

    def test_apply_and_offline_reopen_through_real_host_process(self):
        # The fixture bootstrap does not run Repo. Only exercise the tool lookup.
        (self.parent/"python2").symlink_to(sys.executable)
        self.enterContext(patch.dict(os.environ,PATH=str(self.parent)+os.pathsep+os.environ["PATH"]))
        self.plan("a")
        project(self.root/"escreen")
        server = SimpleNamespace(backend=SimpleNamespace(state=self.parent), stations=SimpleNamespace(saved={}))
        dev = Development(server)
        dev.save(active="local", local=dict(mode="local",id="app"))
        params = dict(op="sdkPlan",mode="local",scope="full",folder=str(self.parent),refresh=True)
        with patch.object(dev_sources,"fetch",return_value=json.dumps(dict(catalog(),full=release())).encode()):
            plan = dev.request(params)
            if not plan["compatible"] or plan["missing"]:
                self.skipTest("Requires a full SDK host")
            key = dev.request(dict(op="sdkApply",token=plan["token"],confirm=True))["job"]["id"]
            deadline = time.monotonic()+15
            while dev.assets.status() and time.monotonic()<deadline:
                time.sleep(.02)
            job = dev.assets.status(key)
            self.assertEqual(job["phase"], "done", job)
            with self.assertRaises(Fault):
                dev.request(dict(op="sdkApply",token=plan["token"],confirm=True))
        reload = Development(server)
        self.assertEqual(reload.data["local"]["id"],"app")
        self.assertEqual(reload.data["scope"],"full")
        with patch.object(dev_sources,"fetch",side_effect=Fault("NETWORK","offline")), \
                patch.object(editor,"discover"), patch.object(editor,"open_project") as launch:
            row=reload.request(params)
            self.assertEqual(row["source"],"offline")
            command=dict(op="sdkOpen",scope="full",mode="local",id=row["profile"]["id"])
            reload.request(command)
            self.assertEqual(launch.call_args.args[1]["checkout"]["root"],str(self.root))
            (self.root/"escreen/tools/escreen").unlink()
            with self.assertRaises(Fault):
                reload.request(command)
            launch.assert_called_once()

    def test_changed_release_and_unconfirmed_operation_cannot_start(self):
        server = SimpleNamespace(backend=SimpleNamespace(state=self.parent), stations=SimpleNamespace(saved={}))
        dev = Development(server)
        with patch.object(dev_sources,"fetch",return_value=json.dumps(dict(catalog(),full=release())).encode()) as fetch, \
                patch("boardduet.dev_sdk.Target.sdk",return_value=dict(root=str(self.root),current=None,
                      inode=1,compatible=True,writable=True,missing=[])):
            row = dev.request(dict(op="sdkPlan",scope="full",mode="local",folder=str(self.parent)))
            command = dict(op="sdkApply",token=row["token"])
            with self.assertRaises(Fault) as ctx:
                dev.request(command)
            self.assertEqual(ctx.exception.code,"CONFIRM_REQUIRED")
            fetch.return_value = json.dumps(dict(catalog(),full=release("b"))).encode()
            dev_sources.query(dev.asset_dir,refresh=True)
            with self.assertRaises(Fault) as ctx:
                dev.request(dict(command,confirm=True))
            self.assertEqual(ctx.exception.code,"SOURCE_CHANGED")
            self.assertFalse(self.root.exists())
            self.assertIsNone(dev.assets.status())
