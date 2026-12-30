import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from boardduet import dev_container, dev_download, dev_host, dev_sources
from boardduet.core import Fault
from boardduet.dev_tasks import AssetTask


class Archive(io.BytesIO):
    def __init__(self, data, status=200, content_range=""):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Range": content_range}


class DistributionSources(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec = dict(target="rk3506", version=1, size=6, url="https://github.com/example/archive",
                         sha256=hashlib.sha256(b"abcdef").hexdigest())
        self.part = self.folder/(self.spec["sha256"]+".part")

    def test_resume_and_range_ignored(self):
        for ranged in (True, False):
            with self.subTest(ranged=ranged), patch("urllib.request.build_opener") as factory:
                stream = Archive(b"def",206,"bytes 3-5/6") if ranged else Archive(b"abcdef")
                factory.return_value.open.side_effect = [Archive(b"abc"),stream]
                with self.assertRaises(Fault) as failure:
                    dev_download.obtain(self.folder, self.spec)
                self.assertEqual(failure.exception.code,"SDK_INTERRUPTED")
                self.assertEqual(self.part.read_bytes(),b"abc")
                status = []
                path = dev_download.obtain(self.folder, self.spec, lambda *args: status.append(args))
                req = factory.return_value.open.call_args.args[0]
                self.assertEqual(req.get_header("Range"),"bytes=3-")
                self.assertFalse(req.has_header("Authorization"))
                self.assertEqual(path.read_bytes(), b"abcdef")
                self.assertFalse(self.part.exists())
                self.assertEqual(status[-1], ("verify",6,6))
                path.unlink()

    def test_wrong_offset_and_unpublished_release(self):
        self.part.write_bytes(b"abc")
        with patch("urllib.request.build_opener") as factory:
            factory.return_value.open.side_effect = [
                Archive(b"ef",206,"bytes 4-5/6"),
                urllib.error.HTTPError("",404,"",{},None)]
            for code in ("SDK_RANGE","SDK_NOT_FOUND"):
                with self.assertRaises(Fault) as failure:
                    dev_download.obtain(self.folder,self.spec)
                self.assertEqual(failure.exception.code,code)
                self.assertEqual(self.part.read_bytes(),b"abc")

    def test_redirect_policy(self):
        req = urllib.request.Request(self.spec["url"])
        redirect = dev_download.AssetRedirect()
        for bad in ("http://github.com/path","https://attacker.invalid/file","https://user:pass@github.com/"):
            with self.assertRaises(Fault):
                redirect.redirect_request(req,None,302,"",{},bad)
        url = "https://release-assets.githubusercontent.com/file?signature=temporary"
        self.assertEqual(redirect.redirect_request(req,None,302,"",{},url).full_url,url)

    def test_image_upgrade_preserves_sdk_but_rechecks_image(self):
        sdk = dict(sdk="0"*64,volume="bd-rk3506-"+"a"*24)
        data = dict(sdk, tag="old",image="sha256:"+"1"*64,source="pull",reference="before")
        self.assertEqual(dev_container.installed_assets(data,"new","before"),sdk)
        self.assertEqual(dev_container.installed_assets(data,"old","after"),sdk)
        self.assertEqual(dev_container.installed_assets(data,"old","before"),data)
        self.assertEqual(dev_container.installed_assets(None,"new",None),{})

    def test_bundled_release_is_pinned_and_keeps_an_existing_local_build(self):
        ref = dev_sources.image_reference(dev_sources.load()["image"])
        self.assertRegex(ref, r"^ghcr\.io/phagestudioescreen/escreen-ubuntu:[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}$")
        built = dict(tag="same-recipe", source="build", image="sha256:"+"a"*64,
                     sdk="b"*64, volume="bd-rk3506-"+"c"*24)
        self.assertEqual(dev_container.installed_assets(built, "same-recipe", ref), built)

    def test_default_build_and_immutable_pull(self):
        self.assertIsNone(dev_sources.image_reference("example.invalid/dev:latest"))
        ref = "ghcr.io/example/dev:v1@sha256:"+"a"*64
        self.assertEqual(dev_sources.image_reference(ref),ref)
        instance = object.__new__(dev_container.Container)
        instance.tag, instance.recipe, instance.data = "local:test", b"recipe", {}
        image_id = "sha256:"+"b"*64
        def execute(args,**kw):
            calls.append(args)
            missing = args[:2] == ["image", "inspect"] and len(calls) == 1
            return subprocess.CompletedProcess(args, int(missing), stdout=image_id.encode())
        instance.execute = execute
        for instance.reference, local, expected in [(None,False,"build"), (ref,False,"pull"), (ref,True,"build")]:
            calls = []
            result = instance._image(local, lambda _:None)
            setup = calls[1] if expected=="pull" else calls[0]
            self.assertEqual(setup[0],expected)
            self.assertEqual(setup[-1],ref if expected=="pull" else "-")
            self.assertIn("--network=none",calls[-1])
            self.assertEqual(result["image"],image_id)

    def test_pinned_docker_cache_revalidated_without_network(self):
        instance = object.__new__(dev_container.Container)
        instance.reference = "ghcr.io/example/dev@sha256:"+"a"*64
        instance.tag, instance.data = "tools:local", {}
        calls = []
        def execute(args, **options):
            calls.append(args)
            if args[0] == "run":
                self.assertIn("--network=none", args)
                self.assertIn("--pull=never", args)
            else:
                self.assertEqual(args[:2], ["image","inspect"])
                self.assertEqual(args[-1], instance.reference)
            return subprocess.CompletedProcess(args, 0, stdout=("sha256:"+"b"*64).encode())
        instance.execute = execute
        phases = []
        result = instance._image(False, phases.append)
        self.assertEqual(result["reference"], instance.reference)
        self.assertEqual(phases, ["testImage"])
        self.assertEqual(calls[-1][0], "run")

    def test_pull_errors_never_autobuild_or_change_installed_state(self):
        instance = object.__new__(dev_container.Container)
        instance.reference = "ghcr.io/example/dev@sha256:"+"a"*64
        instance.data = {"volume":"keep"}
        for cause, code in ((b"401 Unauthorized", "IMAGE_ACCESS"), (b"access denied", "IMAGE_ACCESS"),
                            (b"manifest unknown", "IMAGE_MISSING"), (b"no space left on device", "IMAGE_SPACE"),
                            (b"host not found", "IMAGE_PULL"), (b"TLS handshake timeout", "IMAGE_PULL")):
            calls = []
            def execute(args, **options):
                calls.append(args[0])
                return subprocess.CompletedProcess(args, 1, stderr=cause+b" private-details")
            instance.execute = execute
            with self.subTest(cause=cause), self.assertRaises(Fault) as error:
                instance._image(False, lambda _:None)
            self.assertEqual(error.exception.code, code)
            self.assertNotIn("private-details", str(error.exception))
            self.assertEqual(calls, ["image","pull"])
            self.assertEqual(instance.data, {"volume":"keep"})

    def test_task_survives_refresh_and_failure_keeps_state(self):
        started, release = threading.Event(), threading.Event()
        def prepare(asset, *, local, report):
            report("download",3,6)
            started.set()
            release.wait(2)
            raise Fault("SDK_NOT_FOUND","缺少文件")
        task = AssetTask()
        with patch.object(dev_container.Container,"prepare",side_effect=prepare):
            instance = object.__new__(dev_container.Container)
            key = task.start(instance,"sdk",False)["job"]["id"]
            self.assertTrue(started.wait(1))
            self.assertEqual(task.status()["downloaded"],3)
            with self.assertRaises(Fault):
                task.start(instance,"sdk",False)
            release.set()
            for _ in range(100):
                if not task.status():
                    break
                time.sleep(.01)
            self.assertEqual(task.status(key)["code"],"SDK_NOT_FOUND")
            with self.assertRaises(Fault):
                task.status("other")

    def test_incomplete_sources_do_not_disable_the_local_recipe(self):
        config = self.folder/"sources.json"
        config.write_text('{"version":1,"image":"ubuntu:latest"}')
        with patch.object(dev_sources, "MANIFEST", config):
            self.assertIsNone(dev_sources.image_reference(dev_sources.load()["image"]))
            with self.assertRaises(Fault):
                dev_sources.checkout()
            config.write_text("invalid")
            self.assertEqual(dev_sources.load(),{})

    @unittest.skipUnless(os.getenv("BOARDDUET_SOURCE_QA"), "explicit public Git download")
    def test_public_checkout_and_pinned_modules(self):
        sources = dev_sources.checkout()
        result = dev_host.clone(self.folder,sources)
        self.assertIn("revision",result, result)
        root = self.folder/"escreen"
        self.assertTrue(dev_host.modules(root,sources)["modules"])
        status = dev_host.git(root,"submodule","status")
        self.assertEqual(status.returncode,0)
        self.assertEqual(len(status.stdout.splitlines()),2)
        self.assertTrue(all(row.startswith(b" ") for row in status.stdout.splitlines()))
        self.assertEqual(dev_host.git(root,"status","--porcelain").stdout,b"")
