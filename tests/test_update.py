"""Offline release selection and update access control."""
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from boardduet.core import Fault
from boardduet.updates import (
    LATEST,
    RELEASES,
    VERSION,
    asset_names,
    check_update,
    release_info,
    version_tuple,
)


class Updates(unittest.TestCase):
    def test_platform_packages(self):
        self.assertEqual(asset_names("win32", "AMD64"), ["BoardDuet-Windows-x86_64.exe"])
        self.assertEqual(asset_names("darwin", "arm64"), ["BoardDuet-macOS-arm64.zip"])
        self.assertEqual(asset_names("darwin", "x86_64"), ["BoardDuet-macOS-x86_64.zip"])
        self.assertEqual(asset_names("linux", "x86_64"),
                         ["BoardDuet-Linux-x86_64.tar.gz", "BoardDuet-Linux-x86_64.deb"])
        self.assertEqual(asset_names("linux", "arm64"), [])
        version_tuple(VERSION)

    def test_stable_release_only(self):
        for bad in ("", "1.0", "2.3.4-rc1", "1.0.0/../", "01.2.3", "1.2.3\n"):
            with self.assertRaises(ValueError):
                version_tuple(bad)
        for flag in ("prerelease", "draft"):
            with self.assertRaises(Fault):
                release_info({flag: True, "tag_name": "v2.0.0"}, "1.0.0", "win32", "AMD64")

    def test_links_require_uploaded_package_and_checksum(self):
        exe = "BoardDuet-Windows-x86_64.exe"
        data = {"tag_name": "v1.10.0", "assets": [
            {"name": exe, "state": "uploaded", "browser_download_url": "https://untrusted.invalid/x"},
            {"name": "other.exe", "state": "uploaded"}]}
        result = release_info(data, "1.9.9", "win32", "AMD64")
        self.assertTrue(result["newer"])
        self.assertEqual(result["downloads"], [])
        data["assets"].append({"name": "SHA256SUMS", "state": "uploaded"})
        result = release_info(data, "1.9.9", "win32", "AMD64")
        self.assertEqual(result["downloads"], [{"name": exe, "url": f"{RELEASES}/download/v1.10.0/{exe}"}])
        self.assertEqual(release_info(data, "1.9.9", "darwin", "arm64")["downloads"], [])
        for current in ("1.10.0", "2.0.0"):
            self.assertFalse(release_info(data, current, "win32", "AMD64")["newer"])

    def test_fixed_endpoint_and_offline(self):
        body = json.dumps([{"tag_name": "v" + VERSION, "assets": [], "published_at": "now",
                            "draft": False, "prerelease": False}]).encode()
        with patch("boardduet.updates.urlopen", return_value=io.BytesIO(body)) as get:
            self.assertFalse(check_update()["newer"])
            request = get.call_args.args[0]
            self.assertEqual(request.full_url, LATEST)
            self.assertFalse(request.has_header("Authorization"))
        for error, expected in ((HTTPError(LATEST, 404, "Not found", {}, None), "NO_RELEASE"),
                                (TimeoutError(), "UPDATE_CHECK")):
            with patch("boardduet.updates.urlopen", side_effect=error), self.assertRaises(Fault) as caught:
                check_update()
            self.assertEqual(caught.exception.code, expected)


class Channels(unittest.TestCase):
    def setUp(self):
        self.name = "BoardDuet-Linux-x86_64.tar.gz"

    def row(self, tag, preview=False):
        return {"tag_name": tag, "draft": False, "prerelease": preview, "published_at": "today",
                "assets": [{"state": "uploaded", "name": n} for n in (self.name, "SHA256SUMS")]}

    @patch("boardduet.updates.asset_names", return_value=["BoardDuet-Linux-x86_64.tar.gz"])
    def test_channels_are_disjoint_and_sorted(self, names):
        rows = [self.row("v2.9.0"), self.row("v2.10.0"), self.row("v3.0.0", True),
                dict(self.row("v9.0.0"), draft=True), dict(self.row("v8.0.0"), assets=[]),
                self.row("v7.0.0/other"), self.row("v4.0.0", True)]
        with patch("boardduet.updates.urlopen", return_value=io.BytesIO(json.dumps(rows).encode())):
            info = check_update()
        self.assertEqual(info["latest"], "2.10.0")
        self.assertEqual(info["preview"]["latest"], "4.0.0")
        with patch("boardduet.updates.catalog", return_value=[self.row("v4.0.0", True)]):
            info = check_update()
        self.assertFalse(info["newer"])
        self.assertTrue(info["preview"]["newer"])
        self.assertFalse(info["downloads"])

    @patch("boardduet.updates.asset_names", return_value=["BoardDuet-Linux-x86_64.tar.gz"])
    def test_channel_confirmation_and_changed_version(self, names):
        from boardduet import updater
        with patch.object(updater, "installer_name", return_value=self.name), \
                patch("boardduet.updates.catalog", return_value=[self.row("v3.0.0", True)]), \
                patch("boardduet.updates.download") as download:
            for channel, version, accept, code in [
                ("stable", "3.0.0", True, "STALE_UPDATE"),
                ("preview", "3.0.0", False, "PREVIEW_WARNING"),
                ("preview", "2.0.0", True, "STALE_UPDATE"),
                ("preview", VERSION, True, "STALE_UPDATE")]:
                with self.assertRaises(Fault) as caught:
                    updater.prepare(None, dict(channel=channel, version=version,
                                               accept_preview=accept), 0, "127.0.0.1", False)
                self.assertEqual(caught.exception.code, code)
            download.assert_not_called()

    @patch("boardduet.updates.sys.platform", "linux")
    @patch("boardduet.updates.platform.machine", return_value="x86_64")
    def test_verified_download_rejects_changed_payload(self, machine):
        import hashlib
        import tempfile
        from pathlib import Path
        from boardduet.updates import download
        row = self.row("v3.0.0")
        package = b"data"
        manifest = (hashlib.sha256(package).hexdigest() + "  " + self.name + "\n").encode()
        for asset, value in zip(row["assets"], (package, manifest)):
            asset.update(size=len(value), browser_download_url="https://invalid.example/x")

        def responses(data):
            for content in (manifest, data):
                response = io.BytesIO(content)
                response.geturl = lambda: "https://release-assets.githubusercontent.com/test"
                yield response

        with tempfile.TemporaryDirectory() as tmp:
            with patch("boardduet.updates.open_official", side_effect=responses(package)) as get:
                download(row, self.name, Path(tmp) / "ok")
                self.assertEqual(get.call_args.args[0], RELEASES + "/download/v3.0.0/" + self.name)
            with patch("boardduet.updates.open_official", side_effect=responses(b"oops")):
                with self.assertRaisesRegex(Fault, "SHA-256"):
                    download(row, self.name, Path(tmp) / "bad")


class Deployment(unittest.TestCase):
    def test_deb_install_rollback_and_denied_authorization(self):
        from contextlib import nullcontext
        from pathlib import Path
        import subprocess
        import tempfile
        from boardduet import updater
        from boardduet.core import digest
        with tempfile.TemporaryDirectory() as tmp, patch.object(updater, "instance_lock", nullcontext):
            folder = Path(tmp)
            current, previous = folder / "new.deb", folder / "previous.deb"
            current.write_bytes(b"new")
            previous.write_bytes(b"old")
            job = dict(target="/opt/boardduet/BoardDuet", candidate=current.name,
                       package=current.name, checksum=digest(current), rollback_hash=digest(previous),
                       deb=True, version="1.2.3", previous="1.2.2")
            with patch.object(updater, "install_deb") as install, \
                    patch.object(updater, "restart", side_effect=[OSError(), None]) as start:
                self.assertEqual(updater.apply(folder, job), "rolled_back")
                self.assertEqual([c.args[0] for c in install.call_args_list], [current, previous])
                self.assertEqual([c.args[1] for c in start.call_args_list], ["1.2.3", "1.2.2"])
            with patch.object(updater, "install_deb", side_effect=subprocess.CalledProcessError(126, "pkexec")) as install, \
                    patch.object(updater, "restart") as start:
                self.assertEqual(updater.apply(folder, job), "rolled_back")
                install.assert_called_once_with(current)
                start.assert_called_once_with(job, "1.2.2")

    def test_systemd_managed_restart_uses_user_unit(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from boardduet import updater
        with TemporaryDirectory() as tmp, patch("boardduet.updater.subprocess.run") as run, \
                patch("boardduet.updater.build_opener") as opener:
            (Path(tmp) / "local.json").write_text('{"port":29191}')
            opener.return_value.open.return_value = io.BytesIO(b'{"version":"1.2.3"}')
            updater.restart(dict(state=tmp, managed=True), "1.2.3")
            run.assert_called_once_with(["systemctl", "--user", "restart", "boardduet.service"],
                                        check=True, timeout=60)
