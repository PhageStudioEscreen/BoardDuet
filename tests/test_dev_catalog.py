"""Offline tests for resource discovery, pinning and safe reuse. No Docker engine required."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from boardduet import dev_container, dev_sources, dev_volume, windows_host
from boardduet.core import Fault
from tests.catalog_fixture import catalog, compose, project


class Catalog(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.state/"dev-assets"
        self.fetch = self.enterContext(patch.object(dev_sources, "fetch", return_value=json.dumps(catalog()).encode()))
        self.enterContext(patch.object(windows_host, "desktop", return_value=None))
        self.enterContext(patch("boardduet.dev_container.shutil.which", return_value="docker.exe"))
        self.enterContext(patch.dict(os.environ, DOCKER_HOST="npipe:////./pipe/dockerDesktopLinuxEngine"))
        self.enterContext(patch.object(windows_host, "capture"))
        self.run = self.enterContext(patch.object(dev_container.Container, "execute",
                                                  return_value=subprocess.CompletedProcess([], 0, b"")))

    def test_passive_probe_does_not_fetch_and_query_does_not_install(self):
        c = dev_container.Container(self.state)
        self.assertEqual(c.status()["imageSource"], "missing")
        self.assertEqual(dev_sources.load(self.folder), {})
        self.assertFalse(self.folder.exists())
        self.fetch.assert_not_called()
        assets = c.query_catalog()
        self.assertFalse(assets["image"] or assets["sdk"])
        self.assertEqual(assets["catalogSource"], "online")
        self.assertEqual(assets["imageRef"], catalog()["image"])
        self.assertEqual(assets["sdkVersion"], "2.3.4")
        self.assertEqual(dev_sources.checkout(self.folder), project())
        self.assertEqual(dev_container.Container(self.state).status()["catalogId"], assets["catalogId"])
        self.fetch.assert_called_once_with(dev_sources.CHANNEL)
        self.run.assert_not_called()

    def test_invalid_response_and_offline_refresh_keep_last_valid_catalog(self):
        c = dev_container.Container(self.state)
        self.fetch.side_effect = Fault("SOURCES_NETWORK", "offline")
        with self.assertRaises(Fault):
            c.prepare("image")
        self.run.assert_not_called()
        self.fetch.side_effect = None
        first = c.query_catalog()
        prior = (self.folder/"catalog.json").read_bytes()
        for response in (b"{", b'{"version":1,"version":2}', b"{}", b"null", b"[]"):
            self.fetch.return_value = response
            row = c.query_catalog(refresh=True)
            self.assertEqual(row["catalogSource"], "offline")
            self.assertEqual(row["catalogId"], first["catalogId"])
            self.assertEqual((self.folder/"catalog.json").read_bytes(), prior)
        self.fetch.side_effect = Fault("SOURCES_NETWORK", "offline")
        self.assertEqual(c.query_catalog(refresh=True)["catalogSource"], "offline")
        (self.folder/"catalog.json").write_bytes(prior.replace(b"4.5.6", b"4.5.7"))
        self.assertEqual(dev_sources.load(self.folder), {})
        with self.assertRaises(Fault):
            dev_sources.checkout(self.folder)
        self.run.assert_not_called()

    def test_reject_untrusted_origin_floating_tags_and_unbounded_data(self):
        for key, value in (("version", True), ("repository", "https://example.invalid/evil.git"),
                           ("branch", "--upload-pack"), ("image", "ghcr.io/example:latest"),
                           ("dockerfile", dict(revision="main", sha256="0"*64)), ("unknown", 1),
                           ("sdk", dict(catalog()["sdk"], url="https://example.invalid/file")),
                           ("sdk", dict(catalog()["sdk"], size=0)),
                           ("submodules", {"lvgl":"file:///tmp", "modules/cherryrb":"https://github.com/example/x.git"})):
            with self.subTest(key=key), self.assertRaises(Fault):
                dev_sources.validate(dict(catalog(), **{key:value}))
        with self.assertRaises(Fault):
            dev_sources.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.invalid")

    def test_files_are_lazy_content_addressed_and_verified_before_use(self):
        c = dev_container.Container(self.state)
        c.query_catalog()
        self.fetch.return_value = b"wrong"
        with self.assertRaises(Fault) as exc:
            c.prepare("image", local=True)
        self.assertEqual(exc.exception.code, "RESOURCE_HASH")
        self.run.assert_not_called()
        self.fetch.return_value = b"recipe"
        self.assertEqual(c.resource("dockerfile"), b"recipe")
        url = self.fetch.call_args.args[0]
        self.assertTrue(url.endswith("/"+"2"*40+"/Dockerfile"))
        self.fetch.reset_mock()
        self.assertEqual(c.resource("dockerfile"), b"recipe")
        self.fetch.assert_not_called()
        next(self.folder.glob("*.resource")).write_bytes(b"changed")
        self.fetch.return_value = b"changed"
        with self.assertRaises(Fault):
            c.resource("dockerfile")

    def test_installed_image_and_sdk_survive_update_and_old_profile_offline(self):
        old = catalog()
        record = dict(source="pull", image="sha256:"+"f"*64, reference=old["image"], sdk=old["sdk"]["sha256"],
                      volume="bd-rk3506-"+"e"*24)
        self.folder.mkdir()
        store = self.folder/"installed.json"
        store.write_text(json.dumps(record))
        c = dev_container.Container(self.state)
        self.assertTrue(c.prepare("sdk")["sdk"])
        self.fetch.assert_not_called()
        store.write_text(json.dumps(dict(record, catalog=old)))
        before = store.read_bytes()
        other = dict(old, image=old["image"].replace("4.5.6","4.5.9"), sdk=dict(old["sdk"], sha256="8"*64))
        self.fetch.return_value = json.dumps(other).encode()
        summary = dev_container.Container(self.state).query_catalog(refresh=True)
        self.assertTrue(summary["updateAvailable"] and summary["sdk"])
        self.assertEqual(summary["imageRef"], old["image"])
        self.assertEqual(dev_sources.load(self.folder), other)
        self.assertEqual(dev_container.Container(self.state).spec, old["sdk"])
        self.assertEqual(store.read_bytes(), before)
        self.assertTrue(all(call.args[0][1] == "inspect" for call in self.run.call_args_list))

    def test_app_sdk_update_needs_consent_snapshot_and_keeps_old_volume(self):
        old = catalog()
        record = dict(source="pull", image="sha256:"+"f"*64, reference=old["image"], sdk=old["sdk"]["sha256"],
                      volume="bd-rk3506-"+"e"*24, catalog=old)
        self.folder.mkdir()
        store = self.folder/"installed.json"
        store.write_text(json.dumps(record))
        newer = dict(old, sdk=dict(old["sdk"], sha256="8"*64, url=old["sdk"]["url"].replace("2.3.4","2.3.5")))
        self.fetch.return_value = json.dumps(newer).encode()
        get = lambda: dev_container.Container(self.state)
        offer = get().query_catalog(refresh=True)
        self.assertEqual(offer["newVersion"],"2.3.5")
        self.assertEqual(json.loads(store.read_bytes()), record)
        with patch.object(dev_container,"obtain",return_value=store) as obtain:
            with self.assertRaises(Fault):
                get().update_sdk("expired",lambda *a:None)
            obtain.assert_not_called()

            def fail(args,**kwargs):
                if args[0]=="run":
                    raise Fault("DOCKER_FAILED","interrupted")
                return subprocess.CompletedProcess([],0,b"")
            self.run.side_effect = fail
            with self.assertRaises(Fault):
                get().update_sdk(offer["updateId"],lambda *a:None)
            self.assertEqual(json.loads(store.read_bytes()),record)
            self.run.side_effect = None
            result = get().update_sdk(offer["updateId"],lambda *a:None)
            self.assertTrue(result["sdk"])
            latest = json.loads(store.read_bytes())
            self.assertNotEqual(latest["volume"],record["volume"])
            self.assertEqual(latest["previousSdk"]["volume"],record["volume"])
            self.assertTrue(latest["volume"].endswith(latest["editorSuffix"]))
            self.assertEqual(get().spec,newer["sdk"])
            self.assertFalse(any(c.args[0]==["volume","rm",record["volume"]] for c in self.run.call_args_list))
            with self.assertRaises(Fault):
                get().update_sdk(offer["updateId"],lambda *a:None)

    def image_fixture(self, *, sdk_changed=False):
        old = catalog()
        current = dict(source="pull",image="sha256:"+"f"*64,reference=old["image"],catalog=old,
                       sdk=old["sdk"]["sha256"],volume="bd-rk3506-"+"e"*24)
        self.folder.mkdir()
        (self.folder/"installed.json").write_text(json.dumps(current))
        new = dict(old, image=old["image"].replace("4.5.6","4.6.0").replace("1"*64,"2"*64))
        if sdk_changed:
            new["sdk"] = dict(old["sdk"],sha256="a"*64,url=old["sdk"]["url"].replace("2.3.4","2.3.5"))
        self.fetch.return_value=json.dumps(new).encode()
        dev_sources.query(self.folder,refresh=True)
        return current,new

    def test_image_update_checks_the_exact_pair_and_reuses_existing_sdk(self):
        record,new = self.image_fixture()
        c=dev_container.Container(self.state)
        offer=c.maintenance(new)
        self.assertEqual(offer["latest"],"4.6.0")
        self.assertFalse(offer["withSdk"])
        self.assertNotIn("imagePlan",c.maintenance(None))
        self.assertNotIn("imagePlan",c.maintenance(record["catalog"]))
        with self.assertRaises(Fault):
            c.update_image("stale",lambda *a:None)
        image="sha256:"+"b"*64
        with patch.object(c,"_image",return_value=dict(record,image=image,reference=new["image"])), \
                patch.object(dev_container,"obtain") as obtain:
            c.update_image(offer["imagePlan"],lambda *a:None)
            obtain.assert_not_called()
        result=json.loads(c.store.read_bytes())
        self.assertEqual(result["previousEnvironment"],record)
        self.assertEqual(result["volume"],record["volume"])
        self.assertEqual(result["image"],image)
        self.assertTrue(any("dst=/work/sdk,readonly" in " ".join(r.args[0]) for r in self.run.call_args_list))
        self.assertFalse(any("rm" in r.args[0] for r in self.run.call_args_list))

    def test_image_and_sdk_change_is_not_partially_activated(self):
        record,new = self.image_fixture(sdk_changed=True)
        c=dev_container.Container(self.state)
        offer=c.maintenance(new)
        self.assertTrue(offer["withSdk"])
        image="sha256:"+"c"*64
        before=c.store.read_bytes()
        replacement=dict(record,image=image,reference=new["image"])
        with patch.object(c,"_image",return_value=replacement), \
                patch.object(c,"_import_sdk",side_effect=Fault("SDK_CHECK","failed")) as install:
            with self.assertRaises(Fault):
                c.update_image(offer["imagePlan"],lambda *a:None)
            self.assertEqual(install.call_args.args[0], image)
        self.assertEqual(c.store.read_bytes(),before)
        c=dev_container.Container(self.state)
        volume="bd-rk3506-"+"9"*24
        with patch.object(c,"_image",return_value=replacement),patch.object(c,"_import_sdk",return_value=volume):
            c.update_image(offer["imagePlan"],lambda *a:None)
        result=json.loads(c.store.read_bytes())
        self.assertEqual(result["previousEnvironment"],record)
        self.assertEqual((result["volume"],result["sdk"],result["catalog"]),(volume,new["sdk"]["sha256"],new))

    def test_image_change_refuses_private_manifest_and_busy_firmware_home(self):
        _,new=self.image_fixture()
        c=dev_container.Container(self.state)
        current=c.maintenance(new)
        before=c.store.read_bytes()
        home=dev_volume.FIRMWARE_PROJECT+"_home"
        def invoke(args,**kw):
            value=b""
            if args[:2]==["volume","ls"]:
                value=home.encode()
            if args[:2]==["volume","inspect"] and args[2]==home:
                value=json.dumps(dict(Name=home,Driver="local",Labels={"com.docker.compose.project":dev_volume.FIRMWARE_PROJECT,
                    "com.docker.compose.volume":"home"})).encode()
            if args[0]=="ps":
                value=b"123456"
            return subprocess.CompletedProcess(args,0,value)
        self.run.side_effect=invoke
        with self.assertRaises(Fault) as busy:
            c.update_image(current["imagePlan"],lambda *a:None)
        self.assertEqual(busy.exception.code,"BUSY")
        (self.folder/"rk3506-sdk.json").write_text("{}")
        self.assertNotIn("imagePlan",dev_container.Container(self.state).maintenance(new))
        self.assertEqual(c.store.read_bytes(),before)
        self.assertFalse(any(r.args[0][0] in ("stop","rm","pull","compose") for r in self.run.call_args_list))

    def test_compose_refuses_unsafe_directives_before_docker_up(self):
        for bad in (dict(privileged=True), dict(volumes=["C:/data:/data"]), dict(command=["sh"]),
                    dict(env_file="external"), dict(ports=["22:22"]), dict(cap_add=["ALL"]),
                    dict(image="untrusted"), dict(build=".")):
            config = compose()
            config["services"]["ubuntu"].update(bad)
            c = Mock()
            c.execute.return_value.stdout = b""
            c.resource.return_value = json.dumps(config).encode()
            with self.subTest(bad=bad), self.assertRaises(Fault):
                dev_volume.open_firmware(c, None)
            c.prepare.assert_not_called()
            self.assertEqual([v.args[0][0] for v in c.execute.call_args_list], ["ps"])

    def test_reopen_existing_firmware_does_not_download_or_recreate(self):
        c = Mock(cmd=["docker"])
        image = "sha256:"+"1"*64
        c.prepare.return_value = dict(imageId=image)
        row = dict(Image=image, State=dict(Running=False), HostConfig=dict(Privileged=False),
                   Config=dict(User="builder", Labels={"com.docker.compose.project":dev_volume.FIRMWARE_PROJECT,
                                                        "com.docker.compose.service":"ubuntu"}),
                   Mounts=[dict(Name=dev_volume.FIRMWARE_PROJECT+"_home", Type="volume", Destination="/home/builder", RW=True)])
        c.execute.side_effect = [Mock(stdout=b"c"*64), Mock(stdout=json.dumps(row).encode()), Mock(), Mock()]
        with patch("boardduet.editor.launch"):
            dev_volume.open_firmware(c, None)
        c.resource.assert_not_called()
        self.assertEqual([v.args[0][0] for v in c.execute.call_args_list], ["ps","container","start","exec"])


class CatalogTransport(unittest.TestCase):
    def test_only_bounded_https_and_no_credentials(self):
        body = io.BytesIO(b"x"*(dev_sources.LIMIT+1))
        body.status = 200
        with patch("urllib.request.build_opener") as make:
            make.return_value.open.return_value = body
            with self.assertRaises(Fault):
                dev_sources.fetch(dev_sources.CHANNEL)
            request = make.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, dev_sources.CHANNEL)
            self.assertFalse(request.has_header("Cookie") or request.has_header("Authorization"))
            make.return_value.open.side_effect = TimeoutError("private")
            with self.assertRaises(Fault) as error:
                dev_sources.fetch(dev_sources.CHANNEL)
            self.assertEqual(error.exception.code, "SOURCES_NETWORK")
            self.assertNotIn("private", str(error.exception))
            for status, expected in ((404, "SOURCES_MISSING"), (429, "SOURCES_ACCESS")):
                make.return_value.open.side_effect = HTTPError("private", status, "", {}, None)
                with self.assertRaises(Fault) as error:
                    dev_sources.fetch(dev_sources.CHANNEL)
                self.assertEqual(error.exception.code, expected)
                self.assertNotIn("private", str(error.exception))
