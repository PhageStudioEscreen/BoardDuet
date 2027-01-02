"""Opt-in offline integration with sibling SDK/EScreen worktrees. Never open USB."""

import base64
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from types import SimpleNamespace

from boardduet import simple_device as device, simple_system as system, simple_loader as loader
from boardduet.core import Fault

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "escreen/tools"
DIST = ROOT / "sdk-distribution"
FW = DIST / "scripts/firmware"
PGS = ROOT / "sdk/buildroot/board/rockchip/rk3506/pgs-overlay/usr/libexec/pgs"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


@unittest.skipUnless(all(p.is_dir() for p in (FW, TOOLS, PGS)), "requires SDK and EScreen sources")
class Integration(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                sys, "path", [str(FW), str(TOOLS), str(PGS / "ota"), str(PGS / "history"), *sys.path]
            )
        )
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_embedded_upkeep_matches_device_policy(self):
        vendor = Path(system.__file__).with_name("ota_upkeep.py")
        self.assertEqual(vendor.read_text(), (PGS / "ota/upkeep.py").read_text())

    def test_compact_adapter_preflights_and_can_take_real_source_lock_in_isolation(self):
        # Emulate the old launcher layout: no built-in upkeep or ambient PYTHONPATH.
        # Stop at the real source lock; never request a reboot or access eMMC.
        adapter = Path(device.__file__)
        code = adapter.read_text().replace("/usr/lib/pgs/tools", str(TOOLS))
        code = code.replace("/usr/libexec/pgs/", str(PGS) + "/")
        code = code.replace(str(PGS / "ota/upkeep.py"), str(self.root / "absent"))
        for folder in ("apps", "system", "cache", "backups", "ota-v1"):
            (self.root / "userdata/pgs" / folder).mkdir(parents=True)
        probe = """
import sys
from unittest.mock import patch
from types import SimpleNamespace
class Client:
    folder = Path.cwd() / "userdata/pgs/ota-v1"
    def status(self):
        return dict(phase="verified")
    def request(self, params):
        from catalog import Catalog
        with Catalog(Path.cwd()).guard(["sources"]):
            assert (Path.cwd() / "userdata/pgs/cache/.lock").is_file()
        return params
sys.modules["updater"] = SimpleNamespace(device=Client)
info = lambda: dict(id="fixture")
req = dict(op="ota", id="fixture", params=dict(op="install", token="a"*64, confirm="0.9.7"))
free = SimpleNamespace(free=420 << 20)
with patch("shutil.disk_usage", return_value=free), patch("subprocess.run", side_effect=AssertionError):
    try:
        main(req)
    except Refused as exc:
        assert str(exc) == "NO_SPACE"
    else:
        raise AssertionError("unexpected install")
    assert not (Path.cwd() / "userdata/pgs/cache/.lock").exists()
    free.free = 2**32
    assert main(req) == req["params"]
"""
        helper = adapter.with_name("ota_upkeep.py").read_bytes()
        script = f"__name__ = 'isolated'\n_OTA_HELPER={helper!r}\n" + code + "\n" + probe
        subprocess.run([sys.executable, "-IB", "-"], input=script.encode(), cwd=self.root, check=True, timeout=15)

    def test_signed_media_and_bootstrap_record(self):
        # The build fixture uses its own disposable signing identity and ext4 images.
        import types

        package = types.ModuleType("test_distribution")
        package.__path__ = [str(FW)]
        with patch.dict(sys.modules, {"test_distribution": package}):
            t = module("test_distribution.test_pack", FW / "test_pack.py").Firmware("test_ota_promotion")
            t.setUp()
            self.addCleanup(t.doCleanups)
            t.test_ota_promotion()
            kit = t.sdk.parent / "media"
            doc = kit / "escreen-191-emmc-usb.zip"
            d = {"device": "0" * 64, "layout": "legacy", "version": "0.9.2"}
            with patch.object(system, "TRUST", t.etc / "escreen-ota.pub"):
                view = system.inspect_file(doc, d)
                rootfs = view["images"]["rootfs"]["sha256"]
                with patch.object(system, "BROKEN_ROOTFS", rootfs):
                    with self.assertRaises(Fault) as blocked:
                        system.inspect_file(doc, d)
                    self.assertEqual(blocked.exception.code, "BLOCKED_FIRMWARE")
                system.extract(doc, self.root, d, view)
                self.assertEqual(view["version"], "0.9.3")
                self.assertIs(view["wipe_userdata"], True)
                self.assertEqual(
                    (self.root / "userdata.img").read_bytes(), (t.rockdev / "userdata.img").read_bytes()
                )
                envelope = json.loads((kit / "boardduet.json").read_bytes())
                with self.assertRaises(Fault):
                    system.verify_manifest(json.dumps({"signed": {"format": "boardduet.usb.v1"}}).encode(), d)
                from cryptography.hazmat.primitives.serialization import load_pem_private_key

                key = load_pem_private_key((t.sdk.parent / "offline.key").read_bytes(), password=None)
                for change in (
                    {"wipe_userdata": False},
                    {"images": {k: v for k, v in view["images"].items() if k != "userdata"}},
                ):
                    body = dict(envelope["signed"], **change)
                    raw = system.DOMAIN + json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
                    sig = base64.b64encode(key.sign(raw)).decode()
                    with self.assertRaises(Fault):
                        system.verify_manifest(json.dumps(dict(signed=body, signature=sig)).encode(), d)
                with self.assertRaises(Fault):
                    system.inspect_file(doc, dict(d, version="0.9.4"))
                import transaction as tx
                import manifest

                script = module("test_recovery_usb", FW / "recovery/install.py")
                with tempfile.TemporaryFile() as f:
                    f.write(loader.pending_message(d, json.loads((kit / "boardduet.json").read_bytes())))
                    f.flush()
                    fd = f.fileno()
                    job = tx.read_journal(fd)
                    self.assertEqual(tx.chunk(fd, 32, tx.BCB), tx.RECOVER)
                    self.assertTrue(all(tx.chunk(fd, 512, n) == bytes(512) for n in tx.SEALS))

                    @contextlib.contextmanager
                    def part(k):
                        with (self.root / (k + ".img")).open("rb") as stream:
                            yield stream.fileno()

                    real = Path.read_text

                    def read(path, *a, **kw):
                        return "stable" if str(path) == "/etc/channel" else real(path, *a, **kw)

                    with (
                        patch.object(script, "ROOT", t.root),
                        patch.object(script, "mounted", return_value=contextlib.nullcontext()),
                        patch.object(tx, "identity", return_value=d["device"]),
                        patch.object(tx, "partition", part),
                        patch.object(manifest, "KEY", system.TRUST),
                        patch.object(Path, "read_text", read),
                    ):
                        for name in ("rootfs.img", "userdata.img"):
                            path = self.root / name
                            old = path.read_bytes()
                            path.write_bytes(b"x" + old[1:])
                            with self.assertRaises(tx_error()):
                                script.bootstrap(fd, job)
                            self.assertEqual(tx.chunk(fd, 32, tx.BCB), tx.RECOVER)
                            self.assertTrue(all(tx.chunk(fd, 512, n) == bytes(512) for n in tx.SEALS))
                            path.write_bytes(old)
                        script.bootstrap(fd, job)
                        self.assertEqual(tx.read_journal(fd)["phase"], "provisioned")
                        self.assertEqual(tx.chunk(fd, 32, tx.BCB), bytes(32))
                from boardduet.simple_offline import header, prepare
                from unittest.mock import Mock
                import updater, handoff

                with zipfile.ZipFile(kit / "escreen-191-emmc-offline.zip") as z:
                    params = header(z)
                    folder = self.root / "ota"
                    folder.mkdir()
                    client = updater.Updater(folder, self.root / "status", "0.9.2", system.TRUST)
                    with (
                        patch.object(updater, "device", return_value=client),
                        patch.object(handoff, "recovery_config", return_value={"channel": "stable"}),
                    ):
                        self.assertEqual(device.local_update("local.review", params)["version"], "0.9.3")
                        session = Mock()
                        session.call.side_effect = device.local_update
                        with patch.object(system, "BROKEN_ROOTFS", rootfs):
                            with self.assertRaises(Fault) as blocked:
                                prepare(session, Path(z.filename))
                            self.assertEqual(blocked.exception.code, "BLOCKED_FIRMWARE")
                        session.call.assert_called_once_with("local.review", params)
                        session.prepare.assert_not_called()
                        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=420 << 20)):
                            with self.assertRaises(Fault) as short:
                                prepare(session, Path(z.filename))
                            self.assertEqual(short.exception.code, "NO_SPACE")
                            session.prepare.assert_not_called()
                            with self.assertRaisesRegex(tx_error(), "NO_SPACE"):
                                device.local_update("local.begin", dict(params, nonce="2"*32))
                            self.assertFalse(list(folder.glob("incoming-*")))
                        with self.assertRaises(device.Refused):
                            device.local_update(
                                "local.review",
                                dict(params, **{"offline.sig": base64.b64encode(bytes(64)).decode()}),
                            )
                        params["nonce"] = "1" * 32
                        device.local_update("local.begin", params)
                        for k in ["boot", "rootfs"]:
                            (folder / ("incoming-" + params["nonce"]) / (k + ".gz")).write_bytes(
                                z.read("escreen-191-emmc-" + k + ".img.gz")
                            )
                        with patch.object(
                            handoff, "confirm", return_value={"phase": "rebooting"}
                        ) as confirm:
                            device.local_update("local.install", params)
                            confirm.assert_called_once()
                            self.assertEqual(client.status()["phase"], "verified")

    def test_signed_custom_install_and_stale_plan(self):
        import pgs_pkg.client as package_client
        from pgs_pkg import formats, install_plan

        app = module("test_real_packages", TOOLS / "tests/test_deployment.py")
        t = app.Deployment()
        t.setUp()
        self.addCleanup(t.doCleanups)
        pick = t.package("1.2.0")
        actual = pick.split(":")[1]
        info = formats.load(t.work / "clock/info.json")
        pkg = t.inbox / (actual + ".pgsapp")
        from pgs_pkg import local

        record = local.read_package(pkg)[0]
        asset = dict(
            file="clock.pgsapp",
            url="clock.pgsapp",
            sha256=actual,
            bytes=pkg.stat().st_size,
            unpacked_bytes=record["unpacked_bytes"],
        )
        index = dict(
            format=formats.FORMAT,
            target=formats.TARGET,
            source="lab",
            revision=1,
            apps=[dict(manifest=info, asset=asset)],
            libraries=[t.lib],
        )
        formats.sign(index, t.key)
        cfg = formats.load(t.config)
        cfg["sources"][0]["url"] = "https://github.com/example/lab/releases/latest/download/index.json"
        t.config.write_text(json.dumps(cfg))

        def fetch(location, asset=None, output=None):
            if not asset:
                return formats.canonical(index)
            output.write((pkg if asset["file"] == "clock.pgsapp" else t.runtime).read_bytes())

        original = package_client.Client
        with (
            patch.object(package_client, "Client", lambda root: original(t.root)),
            patch.object(package_client, "fetch", fetch),
        ):
            r = device.catalog("lab")
            self.assertEqual(r["items"][0]["app"], "clock")
            args = SimpleNamespace(
                command="install",
                root=t.root,
                id="clock",
                source="lab",
                version="1.2.0",
                expect=actual,
                plan=True,
                allow_unofficial=True,
                allow_downgrade=False,
                offline=False,
            )
            plan = install_plan.execute(args)
            args.plan = False
            args.expect_state = plan["state_token"]
            self.assertEqual(install_plan.execute(args)["verified"], "installed")
            with self.assertRaisesRegex(install_plan.Refused, "PLAN_CHANGED"):
                install_plan.execute(args)

    def test_authenticated_configuration_roundtrip(self):
        import service
        import storage

        root = self.root
        for k in ("apps", "cache", "backups", "system"):
            (root / "userdata/pgs" / k).mkdir(parents=True)
        (root / "userdata/pgs/system/settings.json").write_text('{"schema_version":1}')
        cid = "c" * 32
        disk = root / "disk"
        (disk / "device").mkdir(parents=True)
        (disk / "device/cid").write_text(cid)
        obj = service.Service(root, cid)
        ident = obj.create(["system"], "机内副本")["id"]
        with (
            patch.object(device, "BASE", root / "userdata/pgs"),
            patch.object(device, "DISK", disk),
            patch.object(service, "Service", return_value=obj),
            patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)),
        ):
            payload = device.archive("export", dict(id=ident))
            obj.store.remove(ident)
            self.assertEqual(device.archive("preview", payload)["count"], 1)
            self.assertFalse(obj.store.ids())
            self.assertEqual(device.archive("import", payload)["verified"], "imported")
            self.assertEqual(obj.store.verify(ident)["name"], "机内副本")
            payload["data"][-1] = "YQ=="
            with self.assertRaises(storage.Problem):
                device.archive("preview", payload)


def tx_error():
    from storage import Problem

    return Problem
