"""BoardDuet application toolchain selection and download recovery."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import zipfile
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener

from boardduet import dev_container, dev_download, dev_sources, dev_volume
from boardduet.core import Fault
from tests.catalog_fixture import catalog


class SDKRelease(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.payload = b"independent SDK"
        self.spec = dict(version=1, target="rk3506", size=len(self.payload),
                         sha256=hashlib.sha256(self.payload).hexdigest(),
                         url="https://github.com/PhageStudioEscreen/sdk/releases/download/example/rk3506-sdk.tar.zst")
        self.part = self.root/(self.spec["sha256"]+".part")

    def test_sdk_choice_keeps_local_install_and_uses_public_on_empty_profile(self):
        current = catalog()
        self.assertEqual(dev_container.checked_sdk(self.root, current), current["sdk"])
        local = dict(self.spec, url=None, sha256="a"*64)
        (self.root/"rk3506-sdk.json").write_text(json.dumps(local))
        self.assertEqual(dev_container.checked_sdk(self.root, current), local)

    def test_sdk_partial_recovery_and_unrelated_offline_package(self):
        c = object.__new__(dev_container.Container)
        c.selection = ""
        c.folder, c.spec, c.data, c.reference = self.root, self.spec, {}, None
        offline = self.root/"rk3506-sdk.tar.zst"
        offline.write_bytes(b"old")
        self.part.write_bytes(self.payload[:3])
        state = c.status()
        self.assertEqual(state["sdkPartial"], 3)
        self.assertFalse(state["offline"])
        self.assertEqual(state["sdkSource"], "download")
        c.spec = dict(self.spec, url=None)
        self.assertEqual(c.status()["sdkSource"], "size")
        c.spec = self.spec
        offline.write_bytes(self.payload)
        self.assertTrue(c.status()["offline"])
        self.assertEqual(c.status()["sdkPartial"], 0)
        self.assertEqual(dev_download.obtain(c.folder, c.spec), offline)

    def test_rate_limit_keeps_partial_and_complete_cache_skips_internet(self):
        self.part.write_bytes(self.payload[:3])
        with patch("urllib.request.build_opener") as factory:
            for code in (403, 429):
                factory.return_value.open.side_effect = HTTPError("", code, "", {"X-RateLimit-Remaining":"0"}, None)
                with self.assertRaises(Fault) as exc:
                    dev_download.obtain(self.root, self.spec)
                self.assertEqual(exc.exception.code, "SDK_LIMIT")
                self.assertEqual(self.part.read_bytes(), self.payload[:3])
            self.part.write_bytes(self.payload)
            self.assertEqual(dev_download.obtain(self.root, self.spec).read_bytes(), self.payload)
            self.assertEqual(factory.return_value.open.call_count, 2)
            self.assertFalse(self.part.exists())

    def test_distribution_pins_public_toolchain_not_firmware(self):
        spec = dev_sources.validate(catalog())["sdk"]
        self.assertTrue(dev_download.valid_spec(spec))
        self.assertRegex(spec["url"], r"^https://github\.com/PhageStudioEscreen/sdk/releases/download/"
                                      r"toolchain-v[0-9]+\.[0-9]+\.[0-9]+/rk3506-sdk\.tar\.zst$")
        self.assertEqual(dev_container.checked_sdk(self.root, catalog()), spec)
        self.assertNotIn("?", spec["url"])
        self.assertTrue(dev_sources.sdk_version(spec))
        for url in (None, 123, self.spec["url"], "https://example.invalid/sdk?access=secret"):
            self.assertEqual(dev_sources.sdk_version(dict(spec, url=url)), "")

    @unittest.skipUnless(os.environ.get("BOARDDUET_SDK_QA"), "explicit public SDK download")
    def test_public_sdk_resume_then_reuse(self):
        spec = dev_sources.query(self.root)[0]["sdk"]
        endpoint = spec["url"].rsplit("/", 1)[0] + "/rk3506-sdk.json"
        with build_opener(dev_download.AssetRedirect()).open(endpoint, timeout=45) as stream:
            self.assertEqual(json.loads(stream.read(4096)), spec)

        class Interrupt(Exception):
            pass

        offset = 4 * 1024**2

        def pause(phase, count, size):
            if phase == "download" and count >= offset:
                raise Interrupt

        with self.assertRaises(Interrupt):
            dev_download.obtain(self.root, spec, pause)
        self.assertEqual((self.root/(spec["sha256"]+".part")).stat().st_size, offset)
        opened = []
        original = dev_download.urllib.request.HTTPSHandler.https_open

        def capture(handler, request):
            self.assertFalse(request.has_header("Authorization") or request.has_header("Cookie"))
            response = original(handler, request)
            opened.append((request.get_header("Range"), response.status))
            return response

        with patch.object(dev_download.urllib.request.HTTPSHandler, "https_open", capture):
            archive = dev_download.obtain(self.root, spec)
            self.assertIn((f"bytes={offset}-", 206), opened)
            self.assertEqual(dev_download.digest(archive), spec["sha256"])
            opened.clear()
            self.assertEqual(dev_download.obtain(self.root, spec), archive)
            self.assertEqual(opened, [])

    @unittest.skipUnless(os.name == "nt" and os.environ.get("BOARDDUET_WINDOWS_SDK_QA") == "1",
                         "explicit Windows Docker SDK and public checkout")
    def test_windows_public_sdk_to_signed_arm_template(self):
        """Run the production Docker path without using an existing profile, project or key."""
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        container = dev_container.Container(self.root)
        existing = set(container.execute(["volume", "ls", "-q"]).stdout.decode().splitlines())

        def own_volume(name, prefix):
            self.assertRegex(name, "^"+prefix+"[0-9a-f]{24}$")
            self.assertNotIn(name, existing)
            self.addCleanup(container.execute, ["volume", "rm", name])

        self.assertEqual(container.prepare("image")["sdkSource"], "download")
        ready = container.prepare("sdk")
        own_volume(container.data["volume"], "bd-rk3506-")
        self.assertTrue(ready["sdk"])
        reopened = dev_container.Container(self.root)
        self.assertTrue(reopened.status()["sdk"])
        self.assertEqual(reopened.data["volume"], container.data["volume"])
        sources = dev_sources.checkout(container.folder)
        project = dev_volume.run(reopened, dict(op="clone", sources=sources))
        self.assertNotIn("error", project)
        checkout = project["checkout"]
        own_volume(checkout["volume"], "bd-escreen-")
        project = dev_volume.run(reopened, dict(op="modules", checkout=checkout, sources=sources))
        self.assertNotIn("error", project)
        self.assertTrue(project["modules"])
        self.assertTrue(reopened.doctor(checkout)["sdk"])

        key = Ed25519PrivateKey.generate()
        output = reopened.package(checkout, "template", SimpleNamespace(signing_key=lambda: key))
        self.assertTrue(output["version"].endswith("-dev"))
        folder = Path(output["folder"])
        index = json.loads((folder/"index.json").read_bytes())
        signature = base64.b64decode(index.pop("signature"), validate=True)
        key.public_key().verify(signature, json.dumps(index, ensure_ascii=False, sort_keys=True,
                                                      separators=(",", ":")).encode())
        package, = folder.glob("*.pgsapp")
        self.assertEqual(dev_download.digest(package), index["apps"][0]["asset"]["sha256"])
        with zipfile.ZipFile(package) as archive:
            self.assertIsNone(archive.testzip())
            elf = archive.read("pgs_template")
            self.assertEqual(elf[:6], b"\x7fELF\x01\x01")  # ELF32, little endian
            self.assertEqual(int.from_bytes(elf[18:20], "little"), 40)  # EM_ARM
