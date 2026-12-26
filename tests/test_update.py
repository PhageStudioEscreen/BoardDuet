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
